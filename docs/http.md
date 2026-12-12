# HTTP 字段

启动前设置 CATALOG_VIEWER_TOKEN、CATALOG_EDITOR_TOKEN 和 CATALOG_PUBLISHER_TOKEN，三个值须各不相同且至少 24 字符。
通过 Authorization: Bearer … 传递凭据。服务监听回环地址时，可直接从同机调用。各角色可用 CATALOG_<ROLE>_ACTOR 绑定稳定业务账号。

| 方法 | 路径 | 输入或作用 |
|---|---|---|
| GET | /healthz | 运行时版本、SQLite 日志模式和当前发布 |
| GET | /v1/profile | 项目场景、查询样例和操作名称 |
| POST | /v1/search | query 对象和可选 observe 布尔值，记录曝光后返回 impression_id |
| POST | /v1/feedback | impression_id、item_id、event |
| GET | /v1/deltas | after、ceiling、limit，游标页只含变更元数据 |
| GET | /v1/releases | 版本、策略摘要和草稿状态 |
| POST | /v1/preview | revision、可选 examples 数组 |
| POST | /v1/ingest | 一个或多个具备 id 和单调 sequence 的 events |
| POST | /v1/stage | policy 对象 |
| POST | /v1/publish | revision、expected_generation、可选校验字段 |
| POST | /v1/rollback | expected_generation、target_generation |
| POST | /v1/operate | command、payload、expected_generation |
| GET | /v1/audit | after |
| GET | /v1/measurements | generation |
| POST | /v1/proof/batches | 开一批留白签：batch_id 与 slips（doi、registered、可选 volume_arrived） |
| GET | /v1/proof/batches?batch_id=… | 查当前版清样、逐签状态与已核/待查/退回汇总 |
| POST | /v1/proof/arrive-volume | 一份公报到馆：batch_id、doi，清样升一版，缺卷签转退回 |
| POST | /v1/proof/sheets | 按当前版清样签发签发单：batch_id、print_opinion（本期付印/等卷合印） |
| GET | /v1/proof/sheets?sheet_id=… | 读签发单快照与 stale 签章标记 |
| POST | /v1/proof/print | 凭 sheet_id 交今日最后印次，需 Idempotency-Key |
| GET | /v1/proof/print-runs?batch_id=… | 列印次（失败与重放都不新增印次） |

清样留白签校对规则：DOI 未收入目录即查无出处，计入“已核”；DOI 有论文登记但公报缺卷，出处无法判定，挂“待查”，换版预演不得给待查签打勾；
别的论文缺卷不影响本签结论。公报补卷到馆后能查到出处的签退回改字，既不算已核也不再挂待查。
签发单是某一版清样的不可变快照，单据上的已核数、待查 DOI、退回 DOI 都绑定该版 proof_digest。
拿补卷前的旧单交印而清样已变时返回 409（签章过期），旧版单据保留、不新增印次；同账号同 Idempotency-Key 重放读回原印次。
`proof` 权限属 editor 与 publisher，`print`（交印）仅 publisher。

变更请求需指定 Idempotency-Key。同账号使用相同键重放内容会读回原结果。换内容须换键。
输入错误、未授权、版本冲突分别返回 400、401/403、409。错误响应带 error 和 message。
