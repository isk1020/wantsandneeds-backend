from math import sqrt


FEATURES = ("brand", "condition", "operation", "color", "strings", "connection", "layout")


def squared_distance(first, second):
    return sum((x - y) ** 2 for x, y in zip(first, second))


def vectors(items):
    lowest = min(item["price"] for item in items)
    width = max(1, max(item["price"] for item in items) - lowest)
    vocabulary = sorted({
        (key, value) for item in items for key, value in item["attributes"].items()
        if key in FEATURES
    })
    return [
        ((item["price"] - lowest) / width,) + tuple(
            0.4 if item["attributes"].get(key) == value else 0.0 for key, value in vocabulary
        )
        for item in items
    ]


def kmeans(points, count):
    # Farthest-point initialization is deterministic across requests on the same data.
    centers = [points[0]]
    while len(centers) < count:
        point = max(points, key=lambda candidate: min(squared_distance(candidate, center) for center in centers))
        if point in centers:
            break
        centers.append(point)

    previous = None
    for _ in range(30):
        assignments = [min(range(len(centers)), key=lambda i: squared_distance(point, centers[i]))
                       for point in points]
        if assignments == previous:
            break
        previous = assignments
        for index in range(len(centers)):
            group = [point for point, assignment in zip(points, assignments) if assignment == index]
            if group:
                centers[index] = tuple(sum(column) / len(group) for column in zip(*group))
    return assignments


def similar_items(items, source_id, limit=3):
    if len(items) < 2:
        return []
    items = sorted(items, key=lambda item: (item["price"], item["id"]))
    source = next((index for index, item in enumerate(items) if item["id"] == source_id), None)
    if source is None:
        return []
    points = vectors(items)
    groups = kmeans(points, min(3, max(1, round(sqrt(len(items))))))
    matches = [
        (squared_distance(points[source], point), item["price"], item["id"], item)
        for index, (point, item) in enumerate(zip(points, items))
        if index != source and groups[index] == groups[source]
    ]
    return [item for _, _, _, item in sorted(matches)[:limit]]
