"""附件上传后清洗管线（`docs/INGEST_CLEANING_PLAN.md`）。

当前进度：**step 2（抽取层）**。已落地 `magic`（魔数真源）与 `extract`（字节→纯文本）。
后续按方案 §6 推进：clean/chunk（step 3）→ embed/pipeline（step 4）→ worker/入队（step 5）
→ MCP 暴露（step 6）→ 存量回填（step 7）。

⚠️ 本包**不接触存储层与数据库**（step 5 的 `worker.py` 例外）：抽取与清洗全部是
「字节 / 字符串进，结果出」的纯函数，便于单测与复用；读文件、写库由调用方负责。
"""
