#!/usr/bin/env python3
"""M2.2 spike: exercise the local MPS BGE-M3 service with 500 real clauses.

Samples 500 distinct clauses from data/standards_work/elements_v2/ (stratified
by text length, so short and long clauses are both covered), then measures:

  * correctness: dim 1024, finite, L2 norm in [0.999, 1.001], repeatability
  * batch throughput over 500 clauses and projected full-corpus time
  * single-question P50/P95 latency (10 business questions)
  * server RSS / system memory / swap before and after the run
  * TEI /embed protocol compatibility (header + shape + parity)

Run with .venv_embed/bin/python scripts/spike_embed_500.py.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import subprocess
import sys
import time
from pathlib import Path

import httpx
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "standards_work" / "elements_v2"
SEED = 20261203

QUESTIONS = [
    "砖混结构承重墙出现八字形斜裂缝怎么定级",
    "钢筋混凝土梁跨中出现竖向裂缝是否影响承载力",
    "砌体结构房屋整体倾斜率超过多少需要加固",
    "框架柱混凝土强度回弹检测不合格如何处理",
    "木结构屋架节点松动如何评定危险性",
    "地基不均匀沉降导致墙体开裂怎么鉴定",
    "多层砖房抗震构造措施不满足现行规范如何评级",
    "悬挑阳台板根部出现水平裂缝的危险性判断",
    "钢结构厂房柱脚螺栓锈蚀严重如何定级",
    "老旧房屋承重墙开洞后如何复核安全性",
]


def collect_clauses() -> tuple[list[dict], int, int]:
    clauses, seen = [], set()
    duplicates = 0
    for path in sorted(DATA.glob("*/elements.json")):
        standard = path.parent.name
        payload = json.loads(path.read_text(encoding="utf-8"))
        for clause in payload.get("clauses", []):
            text = (clause.get("clean_text") or "").strip()
            if not text:
                continue
            key = clause.get("text_sha256") or text
            if key in seen:
                duplicates += 1
                continue
            seen.add(key)
            clauses.append({
                "standard": standard,
                "clause_no": clause.get("clause_no"),
                "part": clause.get("part"),
                "text": text,
            })
    return clauses, len(seen), duplicates


def sample_stratified(clauses: list[dict], count: int) -> list[dict]:
    """Take an equal share from each length decile, then top up if needed."""
    ordered = sorted(clauses, key=lambda item: len(item["text"]))
    rng = random.Random(SEED)
    picked: list[dict] = []
    deciles = 10
    per_decile = math.ceil(count / deciles)
    for bucket in range(deciles):
        lo = len(ordered) * bucket // deciles
        hi = len(ordered) * (bucket + 1) // deciles
        pool = ordered[lo:hi]
        picked.extend(rng.sample(pool, min(per_decile, len(pool))))
    rng.shuffle(picked)
    return picked[:count]


def percentile(values: list[float], q: float) -> float:
    return float(np.percentile(np.asarray(values, dtype=np.float64), q))


def rss_mb(pid: int) -> float | None:
    try:
        out = subprocess.check_output(["ps", "-o", "rss=", "-p", str(pid)], text=True).strip()
        return int(out) / 1024 if out else None
    except (subprocess.CalledProcessError, ValueError):
        return None


def vm_stat() -> dict[str, float]:
    raw = subprocess.check_output(["vm_stat"], text=True)
    page_size = int(re.search(r"page size of (\d+) bytes", raw).group(1))
    total_bytes = int(subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True).strip())
    total_pages = total_bytes / page_size
    pages: dict[str, float] = {}
    for line in raw.splitlines()[1:]:
        match = re.match(r"([^:]+):\s+([0-9]+)\.", line)
        if match:
            pages[match.group(1).strip()] = float(match.group(2))
    free = pages.get("Pages free", 0.0)
    available = free + pages.get("Pages inactive", 0.0) + pages.get("Pages speculative", 0.0)
    return {
        "free_pct": round(100 * free / total_pages, 1),
        "available_pct": round(100 * available / total_pages, 1),
        "wired_pct": round(100 * pages.get("Pages wired down", 0.0) / total_pages, 1),
    }


def swap_usage() -> dict[str, float]:
    raw = subprocess.check_output(["sysctl", "-n", "vm.swapusage"], text=True)
    values = {key: float(value) for key, value in re.findall(r"(\w+) = ([0-9.]+)M", raw)}
    return {key: values.get(key, 0.0) / 1024 for key in ("total", "used", "free")}


def cosine(left: list[float], right: list[float]) -> float:
    a, b = np.asarray(left, dtype=np.float64), np.asarray(right, dtype=np.float64)
    return float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b)))


def norms(vectors: list[list[float]]) -> np.ndarray:
    return np.linalg.norm(np.asarray(vectors, dtype=np.float64), axis=1)


def embedding_inputs(payload: dict) -> list[list[float]]:
    return [item["embedding"] for item in payload["data"]]


def token_lengths(texts: list[str], model_path: str | None) -> list[int]:
    if not model_path:
        return []
    try:
        from tokenizers import Tokenizer
        tokenizer = Tokenizer.from_file(str(Path(model_path) / "tokenizer.json"))
    except Exception:
        return []
    return [len(encoding.ids) for encoding in tokenizer.encode_batch(texts)]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=os.environ.get("EMBED_BASE_URL", "http://127.0.0.1:8081"))
    parser.add_argument("--samples", type=int, default=500)
    parser.add_argument("--full-corpus", type=int, default=24019,
                        help="projection target from the M2.2 plan")
    parser.add_argument("--output", default=str(ROOT / ".run" / "spike_500_report.json"))
    args = parser.parse_args()

    client = httpx.Client(base_url=args.base_url, trust_env=False,
                          timeout=httpx.Timeout(900, connect=5))
    health = client.get("/health")
    health.raise_for_status()
    health = health.json()
    pid = int(health["pid"])

    baseline = {
        "server_rss_mb": rss_mb(pid),
        "vm": vm_stat(),
        "swap": swap_usage(),
    }
    print(f"service: {health['model']} device={health['device']} dtype={health['dtype']} "
          f"dim={health['dim']} max_len={health['max_length']} sha={health['model_sha256'][:16]}")
    print(f"baseline: rss={baseline['server_rss_mb']:.1f} MB free={baseline['vm']['free_pct']}% "
          f"swap_used={baseline['swap']['used']:.2f} GB")

    clauses, unique_total, duplicates = collect_clauses()
    sample = sample_stratified(clauses, args.samples)
    texts = [item["text"] for item in sample]
    lengths = [len(text) for text in texts]
    print(f"sample: {len(sample)} clauses from {unique_total} unique texts "
          f"(skipped {duplicates} duplicates); chars min/med/p90/max = "
          f"{min(lengths)}/{int(np.median(lengths))}/{int(np.percentile(lengths, 90))}/{max(lengths)}")

    # ---- 1. batch correctness / throughput over /v1/embeddings ------------ #
    payload = {"input": texts, "model": health["model"], "encoding_format": "float"}
    started = time.perf_counter()
    response = client.post("/v1/embeddings", json=payload)
    batch_seconds = time.perf_counter() - started
    response.raise_for_status()
    body = response.json()
    vectors = embedding_inputs(body)
    throughput = len(texts) / batch_seconds

    dims = {len(vector) for vector in vectors}
    array = np.asarray(vectors, dtype=np.float64)
    finite = bool(np.isfinite(array).all())
    vector_norms = norms(vectors)
    norm_ok = bool(((vector_norms >= 0.999) & (vector_norms <= 1.001)).all())
    nan_or_inf = int((~np.isfinite(array)).sum())
    correctness = {
        "returned": len(vectors),
        "dims": sorted(dims),
        "all_1024": dims == {1024},
        "finite": finite,
        "nan_or_inf_values": nan_or_inf,
        "norm_min": float(vector_norms.min()),
        "norm_max": float(vector_norms.max()),
        "norm_in_range": norm_ok,
    }

    # ---- 2. repeatability on 10 mixed clauses ----------------------------- #
    repeat_indices = [0, len(texts) // 9, 2 * len(texts) // 9, 3 * len(texts) // 9,
                      4 * len(texts) // 9, 5 * len(texts) // 9, 6 * len(texts) // 9,
                      7 * len(texts) // 9, 8 * len(texts) // 9, len(texts) - 1]
    first, second = {}, {}
    for index in repeat_indices:
        one = {"input": texts[index], "model": health["model"]}
        first[index] = embedding_inputs(client.post("/v1/embeddings", json=one).json())[0]
        second[index] = embedding_inputs(client.post("/v1/embeddings", json=one).json())[0]
    repeat_cosines = [cosine(first[i], second[i]) for i in repeat_indices]
    repeatability = {
        "pairs": len(repeat_cosines),
        "cosine_min": min(repeat_cosines),
        "cosine_max": max(repeat_cosines),
        "all_ge_0_9999": all(value >= 0.9999 for value in repeat_cosines),
    }

    # ---- 3. single-question latency --------------------------------------- #
    latencies: list[float] = []
    for question in QUESTIONS[:2]:  # warm-up, excluded from statistics
        client.post("/v1/embeddings", json={"input": question, "model": health["model"]})
    for question in QUESTIONS:
        started = time.perf_counter()
        result = client.post("/v1/embeddings", json={"input": question, "model": health["model"]})
        result.raise_for_status()
        latencies.append((time.perf_counter() - started) * 1000)
    latency = {
        "requests": len(latencies),
        "min_ms": round(min(latencies), 1),
        "mean_ms": round(float(np.mean(latencies)), 1),
        "p50_ms": round(percentile(latencies, 50), 1),
        "p95_ms": round(percentile(latencies, 95), 1),
        "max_ms": round(max(latencies), 1),
    }

    # ---- 4. TEI /embed protocol compatibility ----------------------------- #
    probe_indices = [0, len(texts) // 2, len(texts) - 1]
    tei_vectors = []
    for index in probe_indices:
        probe = client.post("/embed", json={"inputs": texts[index], "truncate": False})
        probe.raise_for_status()
        assert probe.headers.get("X-Model-SHA256") == health["model_sha256"], "model header mismatch"
        flat = probe.json()
        assert isinstance(flat, list) and len(flat) == 1024, "TEI single-string shape mismatch"
        tei_vectors.append(flat)
    batch_probe = client.post("/embed", json={"inputs": [texts[i] for i in probe_indices],
                                              "truncate": False})
    batch_probe.raise_for_status()
    nested = batch_probe.json()
    assert len(nested) == len(probe_indices) and all(len(row) == 1024 for row in nested), \
        "TEI list shape mismatch"
    parity = [cosine(response_vector, nested[i]) for i, response_vector in enumerate(tei_vectors)]
    tei_protocol = {
        "single_string_flat_1024": True,
        "list_nested_shape": True,
        "x_model_sha256_header": True,
        "openai_vs_tei_cosine_min": min(parity),
    }

    # ---- 5. memory after the run ------------------------------------------ #
    after = {
        "server_rss_mb": rss_mb(pid),
        "vm": vm_stat(),
        "swap": swap_usage(),
    }
    after_health = client.get("/health").json()
    after["mps_allocated_mb"] = after_health.get("mps_allocated_mb")
    after["mps_driver_mb"] = after_health.get("mps_driver_mb")
    after["batches_total"] = after_health.get("batches")

    token_counts = token_lengths(texts, health.get("model_path"))
    truncation = {
        "tokenizer_lengths": len(token_counts),
        "over_max_length": int(sum(1 for count in token_counts if count > health["max_length"])),
        "max_tokens": int(max(token_counts)) if token_counts else None,
        "note": "clauses over max_length are truncated by the service",
    } if token_counts else {"note": "tokenizer.json unavailable"}

    projected = args.full_corpus / throughput
    report = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "service": health,
        "sample": {
            "requested": args.samples,
            "returned": len(sample),
            "unique_corpus_texts": unique_total,
            "chars": {
                "min": min(lengths),
                "median": int(np.median(lengths)),
                "p90": int(np.percentile(lengths, 90)),
                "max": max(lengths),
            },
        },
        "correctness": correctness,
        "repeatability": repeatability,
        "throughput": {
            "clauses": len(texts),
            "seconds": round(batch_seconds, 3),
            "clauses_per_second": round(throughput, 2),
            "projected_24019_seconds": round(projected, 1),
            "projected_24019_minutes": round(projected / 60, 1),
        },
        "latency": latency,
        "tei_protocol": tei_protocol,
        "memory": {"baseline": baseline, "after": after},
        "truncation": truncation,
    }

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---- 6. console summary ----------------------------------------------- #
    print("\n== correctness ==")
    print(f"returned={correctness['returned']} dims={correctness['dims']} finite={finite} "
          f"norm=[{correctness['norm_min']:.6f}, {correctness['norm_max']:.6f}] "
          f"in_range={norm_ok}")
    print(f"repeat cosine min={repeatability['cosine_min']:.8f} "
          f"(>=0.9999: {repeatability['all_ge_0_9999']})")
    print("\n== throughput ==")
    print(f"{len(texts)} clauses in {batch_seconds:.2f}s = {throughput:.2f} chunk/s; "
          f"24,019 clauses ~ {projected / 60:.1f} min")
    print("\n== single-question latency ==")
    print(f"P50={latency['p50_ms']} ms  P95={latency['p95_ms']} ms  "
          f"mean={latency['mean_ms']} ms  max={latency['max_ms']} ms")
    print("\n== memory ==")
    print(f"server RSS: {baseline['server_rss_mb']:.0f} -> {after['server_rss_mb']:.0f} MB; "
          f"free {baseline['vm']['free_pct']}% -> {after['vm']['free_pct']}%; "
          f"swap used {baseline['swap']['used']:.2f} -> {after['swap']['used']:.2f} GB; "
          f"MPS allocated={after['mps_allocated_mb']} MB driver={after['mps_driver_mb']} MB")
    print("\n== TEI /embed ==")
    print(f"single flat 1024={tei_protocol['single_string_flat_1024']} "
          f"batch nested={tei_protocol['list_nested_shape']} "
          f"header={tei_protocol['x_model_sha256_header']} "
          f"parity cosine={tei_protocol['openai_vs_tei_cosine_min']:.8f}")
    print(f"truncation: {truncation.get('over_max_length', 'n/a')} of {len(texts)} clauses exceed "
          f"max_length={health['max_length']}")
    print(f"\nreport written to {output}")

    client.close()
    ok = (correctness["all_1024"] and correctness["finite"] and correctness["norm_in_range"]
          and repeatability["all_ge_0_9999"] and tei_protocol["x_model_sha256_header"])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
