"""Pure Wave 03 offline voting. No retrieval, network or persistence."""

from dataclasses import asdict, dataclass
from fractions import Fraction


CLASSES = {'repair_fund': ('eligible', 'ineligible'), 'safety': ('Asu', 'Bsu', 'Csu', 'Dsu')}
FACTS = ('within_warranty', 'private_noncommon', 'improper_use_or_third_party')

# 前两名接近的判定阈值。top<60% 必须同时满足前两名差距 <20 个百分点，
# 否则一个 60%/15% 的明确倾向会被误判成“接近”。
NEAR_TIE_TOP_PROB = 0.60
NEAR_TIE_GAP = 0.10
NEAR_TIE_TOP_GAP = 0.20


def is_near_tie_distribution(distribution) -> bool:
    """Return True when the top two grades are too close to publish one as the sole tendency."""
    pairs = sorted(
        (
            (str(label), float(weight or 0.0))
            for label, weight in (distribution or {}).items()
            if float(weight or 0.0) > 0
        ),
        key=lambda item: item[1],
        reverse=True,
    )
    if len(pairs) < 2:
        return False
    top_prob = pairs[0][1]
    # Round before comparing so an exact 0.10 gap is not flipped by binary float noise
    # (0.60 - 0.50 == 0.09999999999999998).
    gap = round(top_prob - pairs[1][1], 6)
    if gap < NEAR_TIE_GAP:
        return True
    return top_prob < NEAR_TIE_TOP_PROB and gap < NEAR_TIE_TOP_GAP


@dataclass(frozen=True)
class Neighbor:
    inspection_id: str
    building: str
    label: str
    score: float
    era_gap: int | None
    degraded: bool


def vote(track, neighbors, *, upper_bound, threshold=0.60, facts=None, emergency=False):
    """Neighbors must be authorized, same-track historical A candidates."""
    classes = CLASSES[track]
    bound, tau = Fraction(str(upper_bound)), Fraction(str(threshold))
    if bound <= 0 or not 0 < tau <= 1:
        raise ValueError('invalid normalization bound or threshold')
    result = dict(state='blocked', label=None, reasons=[], distribution={}, n_eff=0.,
                  neighbors=[], unknown_era=0)
    if emergency:
        result['reasons'].append('current_emergency')
        return result
    if track == 'repair_fund':
        for key in FACTS:
            value = (facts or {}).get(key)
            if value is not False:
                result['reasons'].append(('hit:' if value is True else 'unknown:') + key)
        if result['reasons']:
            return result

    totals = dict.fromkeys(classes, Fraction(0))
    squares = Fraction(0)
    buildings = set()
    for n in sorted(neighbors, key=lambda n: (-n.score, n.inspection_id)):
        if n.building in buildings:
            continue
        buildings.add(n.building)
        sim = Fraction(str(n.score)) / bound
        if not 0 <= sim <= 1 or n.label not in totals:
            raise ValueError('invalid candidate score or label')
        gap = n.era_gap
        era = (0 if gap is None or gap < 0 else
               (1, Fraction('0.6'), Fraction('0.3'))[min(gap, 2)])
        result['unknown_era'] += int(era == 0)
        weight = sim * era / (2 if n.degraded else 1)
        totals[n.label] += weight
        squares += weight ** 2
        result['neighbors'].append(dict(**asdict(n), similarity=float(sim), weight=float(weight)))
        if len(buildings) == 30:
            break
    total = sum(totals.values())
    effective = total ** 2 / squares if squares else 0
    result['n_eff'] = float(effective)
    if total:
        result['distribution'] = {g: float(w / total) for g, w in totals.items()}
    winner = max(classes, key=totals.get)
    if effective < 5:
        result.update(state='insufficient', reasons=['low_n_eff' if total else 'zero_weight'])
    elif totals[winner] < tau * total:
        result.update(state='divergent', reasons=['below_threshold'])
    else:
        result.update(state='tendency', label=winner)
    return result
