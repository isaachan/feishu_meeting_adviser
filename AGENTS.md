# Repository instructions

## 开发流程

- 当用户说“加个TODO”时，仅将指定的待办事项添加到 `TODO.md` 文件中，不得在当前轮次中实现该TODO;
- 凡涉及代码变更，必须先划分任务；每完成一个任务，必须 commit 一次;
- 每次修改且测试通过后，需检查是否有重构的必要；每次 commit 前必须运行所有测试（包括 integration）;

## Prod server 只读约束

- 当用户提到“你在 prod server 上，……”时，永远按只读模式操作。需要排查问题时，只做诊断（diagnosis），不做修复（fix）。
- 仅可按用户明确要求将诊断发现报告（diagnosis findings report）落盘；除此之外，不得修改代码、配置或运行状态，绝对不能提交（commit）或推送（push）任何变更。

## Skills

- 在 `.agents/skills` 下加载项目自有的 skills。
