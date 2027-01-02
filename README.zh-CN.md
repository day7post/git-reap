# git-reap

[English](./README.md)

**在 Squash Merge、Rebase Merge 或常规 PR 合并后，安全清理本地 Git 分支与 Worktree。**

解决长期痛点 [`cli/cli#380`](https://github.com/cli/cli/issues/380)：`git branch --merged` 无法识别 Squash / Rebase 合并的 PR，而粗暴删除 `[gone]` 分支又可能误删尚未推送的本地提交。

## 核心特性

- **三层合并识别**：
  1. 祖先提交检测（`git branch --merged`）
  2. **离线 Squash Patch-ID 匹配**：基于 `merge-base..branch` 合成虚拟 squash 提交并用 `git cherry` 精确比对补丁等价性（**100% 离线**）
  3. **离线 Rebase 匹配** + 单次批量 GraphQL PR 状态核验（`--offline` 可跳过）
- **Worktree 感知**：自动识别被 `git worktree` 占用的分支，默认跳过脏工作树。
- **安全可逆**：默认 Dry-run 预览；永不删除 `HEAD`、主分支及受保护分支；每次 `--apply` 均记录 `.git/git-reap-undo.json`，支持 `git-reap undo` 一键恢复。

## 开源协议

[MIT](LICENSE)

PR 信息必须与本地分支 SHA 和目标分支一致，已合并的 PR 还需验证合并提交已经存在于本地基础分支历史。不会根据分支名称相同就删除。
