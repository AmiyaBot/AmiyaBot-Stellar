/* ==========================================================================
   控制台：运行态、聚合指标、能力开关、最近活动。
   数据来自 /api/dashboard（启动期配置 + 记录聚合 + 装配层注入的实时读数），
   5 秒轮询；页面切走或标签页隐藏时停表，不在后台白烧请求。
   ========================================================================== */

(() => {
  "use strict";

  const { ref, computed, onMounted, onBeforeUnmount } = Vue;
  const S = window.Stellar;
  const store = S.store;

  const StDashboard = {
    name: "StDashboard",
    setup() {
      const data = ref(null);
      const error = ref("");
      const loading = ref(true);
      let timer = 0;

      async function load(silent = false) {
        if (!silent) loading.value = true;
        try {
          const { status, data: body } = await S.request("/api/dashboard");
          if (status === 401) return;
          if (!body || !body.status) {
            error.value = body?.message || "读取运行状态失败";
            return;
          }
          data.value = body;
          error.value = "";
        } catch (err) {
          error.value = String(err);
        } finally {
          loading.value = false;
        }
      }

      function schedule() {
        window.clearInterval(timer);
        timer = window.setInterval(() => {
          if (!document.hidden) load(true);
        }, 5000);
      }

      onMounted(() => {
        load();
        schedule();
      });
      onBeforeUnmount(() => window.clearInterval(timer));

      const status = computed(() => data.value?.status || {});
      const stats = computed(() => data.value?.stats || {});
      const live = computed(() => data.value?.live || {});
      const model = computed(() => data.value?.model || {});
      const system = computed(() => data.value?.system || {});
      const mcp = computed(() => data.value?.mcp || {});
      const features = computed(() => data.value?.features || []);
      const recent = computed(() => data.value?.recent || []);
      const concurrency = computed(() => live.value.concurrency || {});

      const subtitle = computed(() => {
        const item = model.value;
        return [
          item.model ? `${item.model}${item.provider ? ` · ${item.provider}` : ""}` : "未配置模型",
          status.value.config_ok ? "配置已加载" : "配置待修复",
          `PID ${system.value.pid || "—"}`,
        ].join(" · ");
      });

      const kpis = computed(() => {
        const st = stats.value;
        const cc = concurrency.value;
        return [
          {
            label: "UPTIME",
            value: S.fmtUptime(status.value.uptime_s),
            sub: status.value.config_ok ? "配置已加载" : "配置校验失败",
            warn: !status.value.config_ok,
          },
          {
            label: "已处理",
            value: S.fmtNumber(st.total || 0),
            sub: `回复 ${st.answered || 0} · 沉默 ${st.skipped || 0}`,
          },
          {
            label: "平均延迟",
            value: st.total ? S.fmtMs(st.avg_ms || 0) : "—",
            sub: st.total ? `p95 ${S.fmtMs(st.p95_ms || 0)} · 最慢 ${S.fmtMs(st.max_ms || 0)}` : "还没有记录",
          },
          {
            label: "出错 / 降级",
            value: `${st.errors || 0} / ${st.degraded || 0}`,
            sub: st.total ? `错误率 ${(((st.errors || 0) / st.total) * 100).toFixed(1)}%` : "还没有记录",
            danger: Boolean(st.errors),
          },
          {
            label: "TOKEN",
            value: S.fmtNumber(st.tokens || 0),
            sub: `工具 ${st.tool_calls || 0} 次 · 失败 ${st.tool_failures || 0}`,
          },
          {
            label: "并发",
            value: cc.limit ? `${cc.active || 0}/${cc.limit}` : "—",
            sub: cc.limit ? `等待 ${cc.waiting || 0} · 活跃会话 ${live.value.sessions ?? 0}` : "装配完成后可读",
            warn: Boolean(cc.limit && cc.active >= cc.limit),
          },
        ];
      });

      const modelRows = computed(() => {
        const item = model.value;
        if (!item.provider) return [];
        return [
          ["模型", item.model || "—"],
          ["端点", item.base_url || `${item.provider} 官方端点`],
          ["视觉模型", item.vision || "跟随主模型"],
          ["思考", `${item.thinking || "服务端默认"}${item.effort ? ` · ${item.effort}` : ""}`],
          ["接话档位", `${item.join_thinking || "继承"}${item.join_effort ? ` · ${item.join_effort}` : ""}`],
          ["采样", `temperature ${item.temperature ?? "—"} · max_tokens ${item.max_tokens || "默认"}`],
          ["超时 / 重试", `${item.timeout_s ?? "—"}s · 重试 ${item.max_retries ?? "—"} 次`],
          ["代理", item.proxy === "on" ? "已启用" : "不使用"],
        ];
      });

      const systemRows = computed(() => {
        const sys = system.value;
        return [
          ["PID", String(sys.pid || "—")],
          ["Python", sys.python || "—"],
          ["配置", sys.config_path || "—"],
          ["配置修改", sys.config_mtime ? S.fmtClock(sys.config_mtime) : "—"],
          ["日志", `${(sys.log_level || "—").toUpperCase()} · ${sys.log_file || "仅控制台"}`],
          ["记录", `${sys.records_capacity || 0} 条 · ${sys.records_file || "仅内存"}`],
          ["启动于", sys.started_at ? S.fmtClock(sys.started_at) : "—"],
        ];
      });

      const distribution = computed(() => {
        const st = stats.value;
        const rows = [];
        const statusMap = st.status || {};
        const modeMap = st.mode || {};
        const serverMap = st.servers || {};
        rows.push({
          title: "状态",
          items: Object.entries(statusMap).map(([key, count]) => ({ text: S.statusMeta(key).label, count })),
        });
        rows.push({
          title: "模式",
          items: Object.entries(modeMap).map(([key, count]) => ({ text: S.modeMeta(key).label, count })),
        });
        rows.push({
          title: "工具",
          items: Object.entries(serverMap).map(([key, count]) => ({ text: key, count })),
        });
        return rows;
      });

      function openRecord(item) {
        store.recordsFocus = item.id;
        location.hash = "#/records";
      }

      function openSection(key) {
        location.hash = `#/${key}`;
      }

      return {
        data, error, loading, status, stats, live, model, system, mcp, features, recent,
        subtitle, kpis, modelRows, systemRows, distribution, openRecord, openSection,
        refresh: () => load(),
        S,
        groupName: S.groupLabel,
      };
    },
    template: `
      <div class="stack">
        <div class="page-head">
          <div>
            <p style="margin: 0">{{ subtitle }}</p>
          </div>
          <div class="page-head-actions">
            <span class="muted" style="font-size: 12px">每 5 秒刷新</span>
            <n-button quaternary size="small" :loading="loading" @click="refresh">立即刷新</n-button>
          </div>
        </div>

        <n-alert v-if="error" type="error" :bordered="false">{{ error }}</n-alert>

        <div class="kpi-grid">
          <div v-for="item in kpis" :key="item.label" class="kpi-card" :class="{ 'is-danger': item.danger, 'is-warn': item.warn }">
            <div class="kpi-label">{{ item.label }}</div>
            <div class="kpi-value">{{ item.value }}</div>
            <div class="kpi-sub" :title="item.sub">{{ item.sub }}</div>
          </div>
        </div>

        <div class="dash-grid">
          <n-card title="模型" size="small">
            <template #header-extra>
              <n-button text size="tiny" type="primary" @click="openSection('profiles')">去配置</n-button>
            </template>
            <dl v-if="modelRows.length" class="kv-list">
              <template v-for="row in modelRows" :key="row[0]">
                <dt>{{ row[0] }}</dt><dd class="mono">{{ row[1] }}</dd>
              </template>
            </dl>
            <div v-else class="empty-line">配置未加载，读不到模型参数。</div>
          </n-card>

          <n-card title="MCP 服务端" size="small">
            <template #header-extra>
              <n-tag size="tiny" :bordered="false">{{ (mcp.servers || []).length }} 个</n-tag>
            </template>
            <div v-if="!(mcp.servers || []).length" class="empty-line">没有配置服务端。</div>
            <div v-else class="stack" style="gap: 8px">
              <div v-for="server in mcp.servers" :key="server.name" class="row-between server-row">
                <div class="grow">
                  <div class="row">
                    <span class="mono" style="font-size: 12.5px">{{ server.name }}</span>
                    <n-tag v-if="!server.enabled" size="tiny" :bordered="false">停用</n-tag>
                  </div>
                  <div class="muted truncate" style="font-size: 11px" :title="server.url">{{ server.url || '地址未填' }}</div>
                </div>
                <n-tag
                  size="tiny"
                  :bordered="false"
                  :type="server.ok === true ? 'success' : server.ok === false ? 'error' : 'default'"
                  :title="server.error || ''"
                >
                  {{ server.ok === true ? '可用 · ' + server.tools + ' 工具' : server.ok === false ? '不可用' : '未探测' }}
                </n-tag>
              </div>
            </div>
          </n-card>

          <n-card title="系统" size="small">
            <template #header-extra><span class="muted mono" style="font-size: 11px">{{ data?.version }}</span></template>
            <dl class="kv-list">
              <template v-for="row in systemRows" :key="row[0]">
                <dt>{{ row[0] }}</dt>
                <dd class="mono truncate" :title="row[1]">{{ row[1] }}</dd>
              </template>
            </dl>
          </n-card>

          <n-card title="回复分布" size="small">
            <template #header-extra><span class="muted" style="font-size: 11px">自启动以来</span></template>
            <div class="stack" style="gap: 10px">
              <div v-for="row in distribution" :key="row.title" class="row row-wrap" style="align-items: flex-start">
                <span class="muted" style="font-size: 12px; width: 34px; flex: none">{{ row.title }}</span>
                <span v-if="!row.items.length" class="muted" style="font-size: 12px">—</span>
                <n-tag v-for="item in row.items" :key="item.text" size="tiny" :bordered="false">
                  {{ item.text }} {{ item.count }}
                </n-tag>
              </div>
              <div v-if="stats.last_ts" class="muted" style="font-size: 11px">
                最近一条 {{ S.fmtClock(stats.last_ts) }} · 内存 {{ stats.total }}/{{ stats.capacity }} 条
              </div>
            </div>
          </n-card>

          <n-card title="能力开关" size="small" class="span-2">
            <template #header-extra><span class="muted" style="font-size: 11px">保存后生效</span></template>
            <div v-if="!features.length" class="empty-line">配置未加载，能力开关不可用。</div>
            <div v-else class="feature-grid">
              <div v-for="item in features" :key="item.name" class="feature" :class="item.state">
                <span class="feature-dot"></span>
                <span class="feature-name">{{ item.name }}</span>
                <span class="feature-detail" :title="item.detail">{{ item.detail }}</span>
              </div>
            </div>
          </n-card>

          <n-card title="最近活动" size="small" class="span-2">
            <template #header-extra><span class="muted" style="font-size: 11px">点一条进入详情</span></template>
            <div v-if="!recent.length" class="empty-line">还没有回复记录。它回应一次就会出现在这里。</div>
            <div v-else class="stack" style="gap: 6px">
              <div v-for="item in recent" :key="item.id" class="recent-item" @click="openRecord(item)">
                <span class="recent-time mono">{{ S.fmtClock(item.ts) }}</span>
                <n-tag size="tiny" :bordered="false" :type="S.statusMeta(item.status).type">
                  {{ S.modeMeta(item.mode).label }}
                </n-tag>
                <span class="recent-text">{{ item.reply || item.text || '（无内容）' }}</span>
                <span class="recent-ms mono">{{ S.fmtMs(item.ms) }}</span>
              </div>
            </div>
          </n-card>
        </div>
      </div>
    `,
  };

  S.views = S.views || {};
  S.views.dashboard = StDashboard;
})();
