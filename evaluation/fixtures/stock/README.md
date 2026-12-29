# 仓库预留

reserve(item, quantity) 只接受正整数数量，布尔值无效。数量无效抛 ValueError。用 warehouse.available 判断可用量，不足抛 NotEnoughStock。失败时原字典不得变化。成功仅累计 reserved 字段，返回更新后可用量。不得扣减实物库存。
