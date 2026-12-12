# 文献翻译独立领取码版

这是与现有网站分开的开源项目。网页只接收本项目的 `LIT-P-...` 领取码，不需要订单号，也不接受其他网站的领取码。每位顾客保留一个码；购买新额度时给同一个码追加 1、5、10 次，或升级为不限次。中文译英文和英文译中文共用额度。成功交付一份 PDF 才扣一次；同一文件、同一方向重新下载已保存的结果不重复扣次。

## 组成

- `dist/`：GitHub Pages 静态网站。代码和页面公开，里面没有可用领取码或服务器密钥。
- `server.py`、`translation_cards.py` 等：独立翻译 API 的源码，需要单独部署。
- `cards_schema.sql`：本项目专用的 `lit_public_translation_*` 表及原子扣次、充值函数。部署到专用数据库更易管理；即使用同一数据库，也不会读取其他网站的订单或卡表。
- `issue_cards.py`：为新顾客生成唯一领取码，只把哈希导入私有数据库，明码写入指定的私有 CSV。
- `topup_card.py`：对已有顾客的原码追加次数或升级不限次。

## 上线

1. 在私有 CloudBase PostgreSQL 数据库执行 `cards_schema.sql`。
2. 单独部署本项目的 API 镜像，设置 `DEEPSEEK_API_KEY`、`CLOUDBASE_PG_REST_URL`、`CLOUDBASE_APIKEY`。密钥只放在云端环境变量。
3. 在 `dist/config.js` 填**本项目专用** API 的 HTTPS 地址。接口未接通前，网页会明确提示暂不能提交。
4. GitHub Pages 发布 `dist/`。此仓库的 Pages 工作流只上传静态页面。
5. 用 `python issue_cards.py --tier 1 --output C:\private\new-customer.csv` 发放新码；追加额度用 `python topup_card.py --tier 5`，按提示输入顾客原码。不限次用 `--tier unlimited`。不要把包含明码的 CSV 上传到 GitHub。
6. 真正向顾客发放前，分别验证四种额度、两种翻译方向、失败不扣次和原结果重下不扣次。

每份文件限可提取文字的 PDF、20 页、5 MB。扫描版 PDF、Word 和图片暂不支持；图表或译文检查失败会提示人工处理。

**当前状态：** 独立网页和专用 API 已部署，2026-12-12 已用一页真实论文 PDF 验证英文译中文生成、下载、单次扣费和原文件重下不重复扣次。测试卡与译文记录已清除。正式顾客仍需先领取本项目的专用码。
