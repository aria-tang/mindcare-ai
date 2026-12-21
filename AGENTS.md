# MindCare AI — AI 编码 Agent 全局指令

> 摘自《MindCare_AI_PRD_Technical_Design_V1.0.md》第十部分 §10.2。所有 AI 编码行为必须遵守。

1. 先阅读 PRD + 技术总设计文档与相关 ADR，再开始改代码。
2. 不得擅自变更技术栈、模块边界、存储职责和产品需求。
3. 存储职责强制边界：
   - MySQL = 业务事实源；
   - MinIO = 原始文件本体；
   - Milvus = 仅向量索引及必要元数据（可从 MySQL 重建）；
   - Redis = 缓存 / 短期状态 / Broker，不作为永久业务事实源；
   - 禁止把文件二进制存入 MySQL 或 Milvus。
4. 所有数据库变更使用 Alembic；所有 API 变更同步 OpenAPI 和前端 Client。
5. 所有跨系统索引更新使用 Outbox 或经批准的可靠机制。
6. 所有用户私有资源必须做服务端资源归属校验。
7. Safety、Consent、RBAC 不能由 Prompt 或模型输出覆盖。
8. 不允许用 Mock 冒充真实集成，不允许跳过失败测试并宣称通过。
9. 不得在日志、Prompt、向量元数据或测试样本中泄露真实敏感信息。
10. 新功能必须有单元 / 集成测试；状态机、权限、幂等和删除传播必须测试。
11. 不得擅自执行生产数据变更或生产部署。
12. 验收未通过不得标记阶段完成；偏差必须写入报告。
13. 一次实现一个阶段；按 Model → Migration → Repository → Service → API → Tests 顺序开发。
14. 设计变更先说明差异及迁移影响，不可静默偏离。

## 当前阶段与状态

- Stage 1：Monorepo、配置、日志、测试骨架。
- 待评审项（DEC-001 ~ DEC-015）见总文档第十一部分，不得由 AI 擅自定案。
