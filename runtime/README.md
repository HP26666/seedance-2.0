# Multi-provider Video Runtime

这是现有 Seedance Skill OS 的本地付费执行层。它不做创意路由，只执行清单中明确指定的供应商与模型。

```powershell
cd runtime
uv sync
uv run seedance-video auth set ark
uv run seedance-video auth set minimax
uv run seedance-video auth set wanxiang
uv run seedance-video auth set vidu
uv run seedance-video auth set kling --field access_key
uv run seedance-video auth set kling --field secret_key
uv run seedance-video validate ../examples/video-runtime/project.yaml
uv run seedance-video validate ../examples/video-runtime/five-provider-project.yaml
uv run seedance-video prepare ../examples/video-runtime/project.yaml
# 人工确认逐镜头成本后，使用 prepare 返回的 approval_id：
uv run seedance-video submit ../examples/video-runtime/project.yaml <approval_id>
uv run seedance-video sync dual-provider-demo --wait
uv run seedance-video finalize ../examples/video-runtime/project.yaml
uv run seedance-video codex install
```

支持 `ark`、`minimax`、`wanxiang`（阿里云百炼/通义万相）、`vidu` 和 `kling`（可灵）。所有运行记录写入 `work/projects/<project_id>/`。真实付费测试默认不运行；API Key 存入系统凭据管理器，环境变量只作为临时覆盖。

五供应商清单示例只用于校验请求契约。可灵官方按积分扣减，但人民币成本取决于账户资源包；对含可灵镜头的清单执行 `prepare` 前，必须通过 `pricing override` 设置 `providers.kling.<model>.rmb_per_credit`，未配置时会拒绝生成审批 ID。
