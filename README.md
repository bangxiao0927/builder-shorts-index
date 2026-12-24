# Builder Shorts 内容索引

DecideSpeak「Shorts」页面的内容来自这个仓库。每条内容是一个短视频（YouTube / Bilibili）加一个真实的项目链接。视频留在原网站，这里只保存链接和说明。

## 怎么投稿

最简单的方式：在应用的 Shorts 页面点「＋投稿」，填表后会打开一个预填好的 GitHub 页面，提交 PR 即可。

手动投稿：在 `entries/` 里新建 `<id>.json`，然后提 PR。

```json
{
  "id": "2026-12-so-arm100",
  "videos": [{"provider": "youtube", "id": "11个字符的视频ID"}],
  "kind": "intro",
  "field": "mech",
  "openness": "open",
  "title": "开源机械臂 SO-ARM100",
  "summary": "几十美元能做的机械臂。",
  "language": "zh",
  "project": {"type": "repo", "url": "https://github.com/TheRobotStudio/SO-ARM100"},
  "relation": "third_party",
  "submitter": "你的GitHub用户名",
  "added_at": "2026-12-24"
}
```

提交前可以本地检查（只需要 Python 3）：

```sh
python3 check.py            # 包含联网检查
python3 check.py --offline  # 只查格式和规则
```

## 规则

| 字段 | 要求 |
|---|---|
| `id` | 3–80 个小写字母、数字或 `-`，不能以 `-` 开头；文件名必须是 `<id>.json`，全仓库唯一 |
| `videos` | 1–2 个，每个网站最多一个；YouTube ID 为 11 位，Bilibili 为 `BV` 开头的 12 位；同一视频只能收录一次 |
| `kind` | `intro`（项目介绍）、`news`（新闻）、`explainer`（讲解） |
| `field` | `tech`、`ai`、`mech` |
| `openness` | `open`、`closed`、`none`（仅限新闻和讲解，且链接类型为 `source`） |
| `title` | 1–60 字 |
| `summary` | 0–200 字 |
| `language` | `zh` 或 `en` |
| `project` | `type` 为 `repo` / `homepage` / `source`；`repo` 只能是 GitHub / GitLab 仓库首页地址；开源项目用官网时必须写 `license`；闭源项目用官网 |
| `relation` | `author`（我是作者）或 `third_party` |
| `submitter` | 你的 GitHub 用户名 |
| `added_at` | `YYYY-MM-DD` |
| `orientation` | 可省略；`portrait`（默认）或 `landscape` |

- 所有链接必须是 `https`，不带用户名密码，不能指向本机或内网。
- `meta`（星数、许可证、链接状态、作者验证等）由索引自动生成，投稿里写了会被拒绝。
- Bilibili 视频不超过 180 秒。
- 一个 PR 只能改 `entries/` 里的文件。

## 作者验证

满足任一条件时，条目显示「作者已验证」：

- GitHub 仓库的所有者就是投稿人；
- 仓库根目录的 `builder-shorts.txt` 里写了投稿人的用户名（一行一个，可带 `@`）；
- 官网的 `https://<域名>/.well-known/builder-shorts.txt` 里写了投稿人的用户名。

## 审核与下架

- PR 的自动检查通过后由维护者人工审核，合并后生效。
- 日志里的 `needs manual review` 表示网站限流或拒绝回答（403 / 429 / 503 等），不算失败，需要维护者亲自打开链接确认。
- 审核时要确认：内容与科技、AI、机械相关；视频和项目确实对应；标题简介属实；不是纯广告。
- `submitter` 必须是发起这个 PR 的 GitHub 账号，否则自动检查直接失败（维护者批量添加走直接提交，不走 PR）；这样别人无法冒填仓库主人的用户名骗到「作者已验证」。
- 不合并改动 `entries/` 以外文件的投稿；尤其是 `.github/`，PR 里的 workflow 改动会影响该 PR 自己的检查结果，绿色对勾不能当依据。
- 下架：项目作者或视频作者开 issue 或提 PR 删除对应文件，核实身份后删除。违法、侵权、恶意链接或误导内容，维护者直接删除。
- 项目链接连续 3 个不同日期检查失败后，会标记为 `link_ok: false`，恢复后自动取消。

## 仓库设置（维护者）

- Settings → Actions → General：启用 Actions，Workflow permissions 允许读写。首次贡献者的 PR 需要维护者批准后才运行检查。
- `feed.json` 由 `publish` 生成（推送到 `main`、每天一次、或在 Actions 页面手动运行）。
- 如果给 `main` 加分支保护，要允许 `github-actions[bot]` 推送，否则 `publish` 无法提交 `feed.json` 和 `status.json`。

## 文件

- `entries/`：投稿
- `feed.json`、`status.json`：自动生成，不要手改
- `check.py`：投稿检查；`build_feed.py`：生成 `feed.json`；`seed.py`：从一个 feed 文件批量导入
- `cases.json`：与应用共用的校验样例
- `tests/`：`python3 -m unittest discover -s tests`
