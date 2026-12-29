from policy import result_band


def summarize(scores):
    if not scores:
        return None
    mean = sum(scores) / len(scores)
    return round(mean), result_band(round(mean))
