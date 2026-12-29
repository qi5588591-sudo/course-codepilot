# 事件格式

format_event(event) 读取 level、message 和可选 trace。level 默认为 info 并转大写，trace 缺失或为空用单个短横线。结果格式为方括号内的等级、空格、trace、空格、正文。正文缺失按空串处理，使用 formatter.compact 压缩空白和截断。最终结果右侧去除多余空格。不得修改 event。
