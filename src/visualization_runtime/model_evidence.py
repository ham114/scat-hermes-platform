"""Lossless compact encoding of repeated per-dataset validation statistics."""

import re


def dataset_rows(summary):
    keys = [re.fullmatch(r"dataset(\d+)\.(.+)", key) for key in summary]
    if not summary or not all(keys) or len({match[1] for match in keys}) < 3:
        return summary
    groups = {}
    for value, match in zip(summary.values(), keys, strict=True):
        columns = tuple(value)
        group_key = (match[2], columns)
        groups.setdefault(group_key, []).append([int(match[1]), *value.values()])
    return {
        "encoding": "dataset_rows_v1",
        "notice": "每行第一个值是完整snapshot.datasets的索引，其余值按columns解释。统计覆盖全部数据，不是预览样本。",
        "fields": [
            {"path": path, "columns": ["dataset", *columns], "rows": rows}
            for (path, columns), rows in groups.items()
        ],
    }


def snapshot_preview(payload, ordinary_preview):
    datasets = payload.get("datasets", [])
    if len(datasets) < 3:
        return ordinary_preview(payload)

    def sample(value, depth=0):
        if depth > 12:
            return "[深层内容见完整snapshot]"
        if isinstance(value, list):
            return [sample(item, depth + 1) for item in value[:1]]
        if isinstance(value, dict):
            return {key: sample(item, depth + 1) for key, item in value.items()}
        return value

    rows = []
    seen = {}
    for index, dataset in enumerate(datasets):
        row = {
            key: sample(dataset[key])
            for key in ("operation", "reference", "array_lengths", "payload")
            if key in dataset
        }
        data = row.get("payload", {}).get("data")
        original = dataset.get("payload", {}).get("data")
        if isinstance(data, dict) and isinstance(original, dict):
            import json

            for key, value in original.items():
                if not isinstance(value, dict):
                    continue
                encoded = json.dumps(value, sort_keys=True, ensure_ascii=False)
                if len(encoded) < 192:
                    continue
                identity = (key, encoded)
                if identity in seen:
                    data[key] = (
                        f"[与dataset{seen[identity]}的data.{key}相同；仅预览省略，运行时完整保留]"
                    )
                else:
                    seen[identity] = index
        rows.append(row)
    return {
        "preview_notice": "全部datasets按原索引列出；各数组仅展示第一个元素，不能据此截取运行时完整数组。",
        "datasets": rows,
    }
