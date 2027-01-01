# 逐项评测证据页

供本地核对已取得的评测记录。可以按业务范围、状态或原文检索，并在单项判定与整轮回答之间切换。页面按行统计首测覆盖，按请求编号统计独立回执。一次请求回答多项，只算一次调用。程序日志与模型结论分别列出，补测不会覆盖首测。

## 生成与查看

需要 Python 3.10 或以上。生成器只读取传入的清单、模板和链接文件的元数据，不连接模型或数据库。应使用可信来源的清单，输出到专用的本地目录。HTML 会包含清单中的原题和原答，禁止将带有内部信息的产物上传到公开仓库。

```sh
cd tools/evidence_report
d="$(mktemp -d)"
python3 test_report.py --fixture "$d"
python3 build.py "$d/example.json" "$d/report.html" --root "$d"
```

在浏览器打开 report.html。示例全部为合成内容。文件中封装了页面和数据，移动后原始材料链接可能无法打开。重新生成同名 HTML 会替换旧输出，应给需保留的版本单独命名。

## 接入字段

| 名称 | 内容 |
|---|---|
| title、note、time | 标题、验收范围及限制、生成时间 |
| rows | 逐项结论，含唯一 id、group、title、state、label、verdict、call 和可选的 expected、source、native、notes |
| state | pass 表示通过，review 表示需复核，fail 表示未通过，pending 表示待完成 |
| follow、related | 补充行设 follow 为真，related 提供关联行的 id 数组 |
| sub、text、answer | 多项同轮时，分别表示从 1 开始的序号、子项题面、子项作答 |
| calls | 按请求编号组织，含 question、answer、received 和可选 model、started、accepted、completed、usage、hash |
| files | 顶层为链接编号到根目录相对路径的映射。行或请求中的 files 为展示名称到链接编号的映射 |

使用回执前，应由证据提供方核对编号、原文及摘要值。查看器不自动判分，不根据题目数量推断完成情况。

## 离线验收

在同一临时目录使用上述示例。交互验收另需可用的 Playwright 和 Chrome。

```sh
python3 test_report.py
node test_view.cjs "$d/example.html"
```

## 从改进清单直接定位证据

在生成的 HTML 路径末尾添加 `#item=` 和经过 URL 编码的条目编号，可以直接打开这一项，跨页也能定位。找不到编号时页面会提示核对快照日期。点击「清除筛选」可回到列表。

首测条目可用 `retests` 数组列出中心确认的复测编号，用 `related` 关联可跳转的条目。首测和复测各有独立筛选，原判与复测判定分别保留。页面不会自行推断问题已修复或版本已经上线。
