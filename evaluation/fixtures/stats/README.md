# 传感器统计

aggregate(rows) 支持可迭代的传感器记录。用 readings.parse_reading 逐项解析，排除无效项并保留有效的零。返回仅含 count 和 mean 的字典。无有效值时 mean 为 None，有效时用 Decimal 计算并以 ROUND_HALF_UP 保留两位小数。
