# Multi-provider Video Runtime

这是现有 Seedance Skill OS 的本地付费执行层。Codex 可以给出供应商建议，但运行时只执行清单中明确指定、并经过用户确认费用的供应商与模型。

```powershell
cd runtime
uv sync
uv run seedance-video auth set ark
uv run seedance-video auth set minimax
uv run seedance-video auth set wanxiang
uv run seedance-video auth set vidu
uv run seedance-video auth set kling --field access_key
uv run seedance-video auth set kling --field secret_key
uv run seedance-video auth login dreamina
uv run seedance-video validate ../examples/video-runtime/project.yaml
uv run seedance-video validate ../examples/video-runtime/five-provider-project.yaml
uv run seedance-video validate ../examples/video-runtime/dreamina-project.yaml
uv run seedance-video prepare ../examples/video-runtime/project.yaml
# 人工确认逐镜头成本后，使用 prepare 返回的 approval_id：
uv run seedance-video submit ../examples/video-runtime/project.yaml <approval_id>
uv run seedance-video sync dual-provider-demo --wait
# 下载完成后，每个镜头都必须人工验收：
uv run seedance-video review record dual-provider-demo <take_id> accept --reason "选片通过"
uv run seedance-video package build ../examples/video-runtime/project.yaml --sync-summary
uv run seedance-video finalize ../examples/video-runtime/project.yaml
uv run seedance-video codex install
```

支持 `ark`、`minimax`、`wanxiang`（阿里云百炼/通义万相）、`vidu`、`kling`（可灵）和 `dreamina`（即梦 CLI）。正式项目位于 `AI视频/视频项目文档/【YYYYMMDD】项目名`，测试项目位于 `AI视频/测试项目文档/【YYYYMMDD】项目名`；运行记录写入项目自己的 `90_运行日志`。最终 accepted 视频可汇总复制到对应的 `视频成片` 或 `测试成片`，但项目内文件始终是权威源。旧清单仍兼容传统 `work/projects/<project_id>` 布局。

```powershell
# 在既有 AI视频 分类中创建项目
uv run seedance-video project init test 20260813 月球惯性分镜 moon-inertia --max-cost-rmb 100

# 旧项目先预览、确认无冲突后再迁移
uv run seedance-video project migrate-preview <旧目录> <新项目目录>
uv run seedance-video project migrate-apply <旧目录> <新项目目录>
# 如需回退，使用迁移生成的映射：
uv run seedance-video project migrate-rollback <新项目目录>/90_运行日志/migration-rollback.json
```

本地参考图、首尾帧和提示词内容都进入付费审批哈希。文件内容发生变化时，旧 `approval_id` 会失效。真实付费测试默认不运行；API Key 存入系统凭据管理器，环境变量只作为临时覆盖。

五供应商兼容清单仍用于原有请求契约。可灵官方按积分扣减，但人民币成本取决于账户资源包；对含可灵镜头的清单执行 `prepare` 前，必须通过 `pricing override` 设置 `providers.kling.<model>.rmb_per_credit`，未配置时会拒绝生成审批 ID。

即梦通过本地 OAuth 会话登录，不保存账号密码或 Cookie。先安装官方 `dreamina` CLI，再执行 `uv run seedance-video auth login dreamina`；无界面环境可追加 `--headless`，随后使用 CLI 返回的 `device_code` 执行 `uv run seedance-video auth checklogin dreamina <device_code> --poll 30` 完成授权。也可以用 `DREAMINA_CLI_BIN` 指向固定版本的可执行文件。

即梦会员积分按本地策略 `120 积分 = 1 元`换算。CLI 当前没有提交前报价接口，因此每个即梦镜头都必须显式填写 `native_options.dreamina.estimated_credits`。该值进入审批哈希，修改后旧 `approval_id` 自动失效；任务完成后，如 CLI 返回实际扣除积分，运行时会按相同比率回写 `actual_cost_rmb`。

即梦路由规则：无参考素材走 `text2video`，单首帧走 `image2video`，首尾帧走 `frames2video`，混合图/视频/音频走 `multimodal2video`。智能多帧必须显式设置 `workflow: multiframe`，模型填 `multiframe-fixed`，防止把普通参考图误当成有顺序的故事帧。
