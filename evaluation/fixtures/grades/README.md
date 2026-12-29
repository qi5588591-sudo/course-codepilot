# 成绩统计

summarize(scores) 接收整数成绩，忽略 None 缺考项，其他值均须处于 0 到 100 之间，越界抛出 ValueError。没有有效成绩时返回 None。平均分保留一位小数，使用 Python round。返回二元组（平均分、等级字符串）。统一复用 policy.result_band 转换等级，A、B、C 的下限依次为 85、70、60，其他为 D。
