"""G5 selective metrics. Abstentions remain false negatives on the full set."""

from collections import Counter

from core.inference import CLASSES


def metrics(track, training_labels, predictions, *, calibrated, facts_verifiable=True):
    classes = CLASSES[track]
    training = Counter(training_labels)
    majority = max(classes, key=lambda g: training[g]) if training else None
    matrix = {g: dict.fromkeys((*classes, 'abstain'), 0) for g in classes}
    baseline = {g: dict.fromkeys(classes, 0) for g in classes}
    states, reasons = Counter(), Counter()
    n = t = c = baseline_correct = adjacent = 0
    for p in predictions:
        truth, state, guess = p['truth'], p['state'], p['label']
        n += 1
        states[state] += 1
        reasons.update(p['reasons'])
        if majority is not None:
            baseline[truth][majority] += 1
        if state == 'tendency':
            t += 1
            c += guess == truth
            baseline_correct += truth == majority
            adjacent += abs(classes.index(guess) - classes.index(truth)) <= 1
        matrix[truth][guess if state == 'tendency' else 'abstain'] += 1
    support = {g: sum(matrix[g].values()) for g in classes}
    recall = {g: matrix[g][g] / support[g] if support[g] else 0 for g in classes}
    f1 = {}
    for g in classes:
        denom = support[g] + sum(row[g] for row in matrix.values())
        f1[g] = 2 * matrix[g][g] / denom if denom else 0
    macro = sum(f1.values()) / len(classes)
    n_min = min(support.values())
    minority = min(recall[g] for g in classes if support[g] == n_min)
    base_errors = t - baseline_correct if majority is not None else None
    gain = (base_errors - (t - c)) / base_errors if base_errors else None
    coverage = t / n if n else None
    accuracy = c / t if t else None
    gates = dict(calibration=calibrated, coverage=bool(n and 10*t >= 3*n),
                 selective_accuracy=bool(t and 5*c >= 4*t),
                 zeror_gain=gain is not None and gain >= .30,
                 macro_f1=macro >= (.70 if track == 'repair_fund' else .55))
    extra = {}
    if track == 'repair_fund':
        gates['minority_recall'] = minority >= .60
        extra['minority_recall'] = minority
    else:
        gates['adjacent'] = bool(t and 10*adjacent >= 9*t)
        extra.update(adjacent_hits=adjacent, adjacent_selective=adjacent/t if t else None,
                     adjacent_all=adjacent/n if n else None)
    verified = n >= 200 and n_min >= 20 and facts_verifiable
    return dict(N=n, T=t, C=c, abstentions=n-t, states=states, reasons=reasons,
                coverage=coverage, selective_accuracy=accuracy, matrix=matrix, support=support,
                n_min=n_min, macro_f1=macro, f1=f1, recall=recall, gates=gates,
                verdict=('unverified' if not verified else 'passed' if all(gates.values()) else 'failed'),
                zeror=dict(label=majority, matrix=baseline, accuracy=support[majority]/n
                           if n and majority else None, selective_errors=base_errors,
                           selective_error_rate=base_errors/t if t and majority else None,
                           relative_error_reduction=gain), **extra)
