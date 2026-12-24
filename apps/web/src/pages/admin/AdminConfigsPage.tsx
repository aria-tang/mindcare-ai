/** 配置版本：查看模型/Prompt/安全规则的版本目录，激活与回滚均需二次确认。 */

import { useState } from "react";

import {
  activateConfig,
  getConfig,
  listConfigs,
  rollbackConfig,
} from "../../features/admin/api";
import type { AdminConfigDetail } from "../../features/admin/api";
import { InlineConfirm } from "../../features/admin/InlineConfirm";
import { formatTime } from "../../features/admin/format";
import { useAdminQuery } from "../../features/admin/use-admin-query";
import {
  EmptyState,
  ErrorState,
  LoadingState,
  PageHeader,
  SectionCard,
  StatusPill,
  subtleButton,
} from "../../components/states";

const CONFIG_TYPE_LABELS: Record<string, string> = {
  model_profile: "模型 Profile",
  prompt: "Prompt 模板",
  safety_rules: "安全规则",
};

export function AdminConfigsPage() {
  const { data, error, loading, reload } = useAdminQuery(listConfigs, "");
  const [detail, setDetail] = useState<AdminConfigDetail | null>(null);
  const [detailBusy, setDetailBusy] = useState<string | null>(null);

  async function openDetail(configType: string, configKey: string) {
    const key = `${configType}:${configKey}`;
    if (detail && `${detail.config_type}:${detail.config_key}` === key) {
      setDetail(null);
      return;
    }
    setDetailBusy(key);
    try {
      setDetail(await getConfig(configType, configKey));
    } finally {
      setDetailBusy(null);
    }
  }

  async function refreshDetail(configType: string, configKey: string) {
    setDetail(await getConfig(configType, configKey));
    reload();
  }

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Config"
        title="配置版本"
        description="配置以版本方式管理：激活新版本归档旧版本，回滚会生成新版本并记录来源。"
      />

      {loading && !data ? <LoadingState /> : null}
      {error ? <ErrorState error={error} onRetry={reload} /> : null}

      {data ? (
        <SectionCard title={`配置目录（${data.items.length}）`}>
          {data.items.length === 0 ? (
            <EmptyState title="暂无版本化配置" />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead className="text-xs text-muted">
                  <tr className="border-b border-line">
                    <th className="py-2 pr-3 font-normal">配置</th>
                    <th className="py-2 pr-3 font-normal">当前版本</th>
                    <th className="py-2 pr-3 font-normal">版本数</th>
                    <th className="py-2 pr-3 font-normal">运行时一致性</th>
                    <th className="py-2 pr-3 font-normal">操作</th>
                  </tr>
                </thead>
                <tbody>
                  {data.items.map((item) => {
                    const key = `${item.config_type}:${item.config_key}`;
                    return (
                      <tr key={key} className="border-b border-line last:border-b-0">
                        <td className="py-3 pr-3">
                          <p className="text-ink">{item.config_key}</p>
                          <p className="text-xs text-muted">
                            {CONFIG_TYPE_LABELS[item.config_type] ?? item.config_type}
                          </p>
                        </td>
                        <td className="py-3 pr-3 font-mono text-xs">
                          {item.active_version ?? "—"}
                        </td>
                        <td className="py-3 pr-3 text-xs">{item.version_count}</td>
                        <td className="py-3 pr-3">
                          {item.drift === null ? (
                            <StatusPill tone="muted">未知</StatusPill>
                          ) : item.drift ? (
                            <StatusPill tone="danger">与运行时不一致</StatusPill>
                          ) : (
                            <StatusPill tone="brand">一致</StatusPill>
                          )}
                        </td>
                        <td className="py-3 pr-3">
                          <button
                            type="button"
                            className={subtleButton}
                            disabled={detailBusy === key}
                            onClick={() => {
                              void openDetail(item.config_type, item.config_key);
                            }}
                          >
                            {detail && `${detail.config_type}:${detail.config_key}` === key
                              ? "收起"
                              : "版本列表"}
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </SectionCard>
      ) : null}

      {detail ? (
        <SectionCard
          title={`版本 · ${detail.config_key}`}
          hint={`当前激活：${detail.active_version ?? "无"}`}
          action={
            <div className="flex gap-2">
              <InlineConfirm
                label="回滚上一版"
                confirmLabel="确认回滚"
                description="将生成一个新版本并指向上一版本内容"
                onConfirm={async () => {
                  await rollbackConfig(detail.config_type, detail.config_key);
                  await refreshDetail(detail.config_type, detail.config_key);
                }}
              />
              <button type="button" className={subtleButton} onClick={() => setDetail(null)}>
                关闭
              </button>
            </div>
          }
        >
          {detail.versions.length === 0 ? (
            <EmptyState title="暂无版本" />
          ) : (
            <ul className="space-y-2">
              {detail.versions.map((version) => {
                const isActive = version.version === detail.active_version;
                return (
                  <li
                    key={version.version}
                    className="rounded-xl border border-line bg-canvas px-3 py-3"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-mono text-sm text-ink">{version.version}</span>
                        <StatusPill tone={isActive ? "brand" : "muted"}>{version.status}</StatusPill>
                        {version.rollback_of_version ? (
                          <span className="text-xs text-muted">
                            回滚自 {version.rollback_of_version}
                          </span>
                        ) : null}
                      </div>
                      <div className="flex items-center gap-2">
                        <span className="text-xs text-muted">
                          激活于 {formatTime(version.activated_at)}
                        </span>
                        {isActive ? null : (
                          <InlineConfirm
                            label="激活"
                            confirmLabel="确认激活"
                            description={`切换到 ${version.version}`}
                            onConfirm={async () => {
                              await activateConfig(
                                detail.config_type,
                                detail.config_key,
                                version.version,
                              );
                              await refreshDetail(detail.config_type, detail.config_key);
                            }}
                          />
                        )}
                      </div>
                    </div>
                    {version.change_summary ? (
                      <p className="mt-2 text-xs text-muted">{version.change_summary}</p>
                    ) : null}
                    <p className="mt-1 font-mono text-xs text-muted">
                      checksum: {version.checksum.slice(0, 12)}…
                    </p>
                  </li>
                );
              })}
            </ul>
          )}
        </SectionCard>
      ) : null}
    </div>
  );
}
