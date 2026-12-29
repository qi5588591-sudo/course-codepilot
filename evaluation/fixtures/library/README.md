# 图书归还

return_book(record, returned) 接收可变借阅字典和 datetime.date 归还日期。只有 status 等于 open 才能归还。日期早于 start 或重复归还抛出 ValueError 且不修改原记录。成功时将 status 设为 closed 并写入 returned 字段。返回非负的逾期天数，到期当天不计，沿用 calendar_rules.deadline。periodical 借期为 7 天，其余为 21 天。
