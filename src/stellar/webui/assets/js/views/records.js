/* ==========================================================================
   回复记录：左侧时间线 + 右侧详情。
   一条记录回答四件事：收到什么 / 凭什么这么说 / 做了什么 / 最后发了什么。
   列表 5 秒轮询，详情不轮询——正在读的那一条不该自己跳走。
   ========================================================================== */

(() => {
  "use strict";

  const { ref, reactive, computed, onMounted, onBeforeUnmount, watch } = Vue;
  const S = window.Stellar;
  const store = S.store;

  const LIMIT = 60;

  const StRecordsView = {
    name: "StRecordsView",
    setup() {
      const list = ref([]);
      const total = ref(0);
      const enabled = ref(true);
      const capacity = ref(0);
      const file = ref("");
      const loading = ref(false);
      const error = ref("");
      const selected = ref("");
      const detail = ref(null);
      const detailLoading = ref(false);
      const filters = reactive({ status: "", mode: "", channel: "", q: "" });
      let timer = 0;
      let debounce = 0;

      const statusOptions = [
        { label: "全部状态", value: "" },
        { label: "已回复", value: "ok" },
        { label: "降级", value: "degraded" },
        { label: "未发言", value: "skipped" },
        { label: "出错", value: "error" },
      ];
      const modeOptions = [
        { label: "全部模式", value: "" },
        { label: "问答", value: "answer" },
        { label: "主动接话", value: "join" },
        { label: "命令", value: "command" },
        { label: "跳过", value: "skip" },
      ];
      const channelOptions = [
        { label: "全部渠道", value: "" },
        { label: "群聊", value: "group" },
        { label: "私聊", value: "direct" },
        { label: "频道", value: "channel" },
      ];

      function query(offset) {
        const params = new URLSearchParams();
        params.set("limit", String(LIMIT));
        params.set("offset", String(offset));
        if (filters.status) params.set("status", filters.status);
        if (filters.mode) params.set("mode", filters.mode);
        if (filters.channel) params.set("channel", filters.channel);
        if (filters.q.trim()) params.set("q", filters.q.trim());
        return params.toString();
      }

      async function loadList(silent = false) {
        if (loading.value) return;
        loading.value = true;
        try {
          const { data } = await S.request(`/api/records?${query(0)}`);
          if (!data.ok) {
            error.value = data.message || "读取记录失败";
            return;
          }
          enabled.value = data.enabled !== false;
          capacity.value = data.capacity || 0;
          file.value = data.file || "";
          total.value = data.total || 0;
          list.value = data.records || [];
          error.value = "";
          S.needGroupNames(list.value.map((item) => item.channel_id).filter(Boolean));
          if (selected.value && !list.value.some((item) => item.id === selected.value)) {
            selected.value = "";
            detail.value = null;
          }
        } catch (err) {
          error.value = String(err);
        } finally {
          loading.value = false;
        }
      }

      async function loadMore() {
        if (loading.value) return;
        loading.value = true;
        try {
          const { data } = await S.request(`/api/records?${query(list.value.length)}`);
          if (data.ok) list.value = list.value.concat(data.records || []);
        } finally {
          loading.value = false;
        }
      }

      async function open(id) {
        if (!id || detailLoading.value) return;
        selected.value = id;
        detailLoading.value = true;
        detail.value = null;
        try {
          const { status, data } = await S.request(`/api/records/${encodeURIComponent(id)}`);
          if (status === 404) {
            S.toast("这条记录不在了", "warning", data.message || "");
            selected.value = "";
            return;
          }
          detail.value = data.record || null;
        } catch (err) {
          error.value = String(err);
        } finally {
          detailLoading.value = false;
        }
      }

      function refresh() {
        loadList();
        if (selected.value) open(selected.value);
      }

      async function clearAll() {
        const { data } = await S.request("/api/records/clear", { method: "POST", body: "{}" });
        if (!data.ok) return S.toast("清空失败", "error", data.message);
        selected.value = "";
        detail.value = null;
        S.toast("已清空内存里的记录", "success", `移除 ${data.removed || 0} 条`);
        await loadList();
      }

      watch(
        () => [filters.status, filters.mode, filters.channel],
        () => loadList(),
      );
      watch(
        () => filters.q,
        () => {
          window.clearTimeout(debounce);
          debounce = window.setTimeout(() => loadList(), 280);
        },
      );

      onMounted(async () => {
        await loadList();
        if (store.recordsFocus) {
          const target = store.recordsFocus;
          store.recordsFocus = "";
          open(target);
        }
        timer = window.setInterval(() => {
          if (!document.hidden && !selected.value) loadList(true);
        }, 5000);
      });
      onBeforeUnmount(() => {
        window.clearInterval(timer);
        window.clearTimeout(debounce);
      });

      // ---------------------------------------------------------- 详情派生

      const rec = computed(() => detail.value || {});
      const inbound = computed(() => rec.value.inbound || {});
      const trigger = computed(() => rec.value.trigger || {});
      const context = computed(() => rec.value.context || {});
      const agent = computed(() => rec.value.agent || {});
      const outbound = computed(() => rec.value.outbound || {});

      const llmCalls = computed(() => agent.value.llm_calls || []);
      const toolCalls = computed(() => agent.value.tool_calls || []);
      const stages = computed(() => rec.value.stages || []);

      const contextBlocks = computed(() => [
        { key: "system", label: "系统提示词", text: context.value.system || "" },
        { key: "style", label: "群风格块", text: context.value.style || "" },
        { key: "memory", label: "群记忆块", text: context.value.memory || "" },
        { key: "group", label: "群近况块", text: context.value.group || "" },
      ]);

      const triggerRows = computed(() => {
        const t = trigger.value;
        const rows = [
          ["来源", t.origin || "—"],
          ["判定", t.action || "—"],
          ["理由", t.reason || "—"],
        ];
        if (t.score !== null && t.score !== undefined) rows.push(["分数", String(t.score)]);
        if (t.confidence !== null && t.confidence !== undefined) rows.push(["置信度", String(t.confidence)]);
        if (t.willingness !== null && t.willingness !== undefined) rows.push(["意愿", String(t.willingness)]);
        if (t.focus) rows.push(["焦点", t.focus]);
        if (t.judge) rows.push(["判官", t.judge]);
        if (t.reply_chain) rows.push(["回我连击", String(t.reply_chain)]);
        return rows;
      });

      const headerRows = computed(() => {
        const item = rec.value;
        if (!item.id) return [];
        const user = item.user || {};
        return [
          ["时间", S.fmtClock(item.ts)],
          ["耗时", S.fmtMs(item.ms)],
          ["用户", `${user.name || "—"}${user.admin ? "（管理员）" : ""}`],
          ["会话", item.session_key || "—"],
          ["渠道", `${S.channelMeta(item.channel).label}${item.channel_id ? ` · ${S.groupLabel(item.channel_id)}` : ""}`],
          ["消息", item.message_id || "—"],
          ["来源", item.origin || "—"],
        ];
      });

      const outboundChips = computed(() => {
        const o = outbound.value;
        const chips = [];
        if (o.at) chips.push("带 @");
        if (o.model_voice) chips.push("模型选择语音");
        if (o.voice) chips.push("语音");
        if ((o.images || []).length) chips.push(`${o.images.length} 张图`);
        if ((o.buttons || []).length) chips.push(`${o.buttons.length} 个按钮`);
        if (o.ticket) chips.push(`票据 ${o.ticket}`);
        return chips;
      });

      return {
        list, total, enabled, capacity, file, loading, error, selected, detail, detailLoading,
        filters, statusOptions, modeOptions, channelOptions,
        loadList, loadMore, open, refresh, clearAll,
        rec, inbound, trigger, context, agent, outbound, llmCalls, toolCalls, stages,
        contextBlocks, triggerRows, headerRows, outboundChips,
        S, store,
      };
    },
    template: `
      <div class="stack">
        <div class="page-head">
          <div>
            <p style="margin: 0">
              <template v-if="enabled">内存 {{ total }}/{{ capacity }} 条 · {{ file || '仅内存' }}</template>
              <template v-else>记录已关闭（webui.record_capacity = 0）</template>
            </p>
          </div>
          <div class="page-head-actions">
            <n-popconfirm @positive-click="clearAll">
              <template #trigger><n-button quaternary size="small" type="error">清空记录</n-button></template>
              清空内存里的记录？归档文件不会删。
            </n-popconfirm>
            <n-button quaternary size="small" :loading="loading" @click="refresh">刷新</n-button>
          </div>
        </div>

        <n-alert v-if="error" type="error" :bordered="false">{{ error }}</n-alert>

        <div class="split">
          <aside class="split-side">
            <div class="stack" style="gap: 8px">
              <n-input v-model:value="filters.q" size="small" clearable placeholder="搜内容、用户、会话" />
              <div class="row" style="gap: 6px">
                <n-select v-model:value="filters.status" :options="statusOptions" size="small" style="flex: 1" />
                <n-select v-model:value="filters.mode" :options="modeOptions" size="small" style="flex: 1" />
              </div>
              <n-select v-model:value="filters.channel" :options="channelOptions" size="small" />

              <div class="muted" style="font-size: 11.5px">共 {{ total }} 条</div>

              <div class="list-scroll">
                <div v-if="!list.length" class="empty-line">还没有回复记录。它回应一次就会出现在这里。</div>
                <div v-else class="stack" style="gap: 0">
                  <div
                    v-for="item in list"
                    :key="item.id"
                    class="entry"
                    :class="{ 'is-active': item.id === selected }"
                    @click="open(item.id)"
                  >
                    <div class="entry-head">
                      <n-tag size="tiny" :bordered="false" :type="S.statusMeta(item.status).type">
                        {{ S.statusMeta(item.status).label }}
                      </n-tag>
                      <n-tag size="tiny" :bordered="false" :type="S.modeMeta(item.mode).type">
                        {{ S.modeMeta(item.mode).label }}
                      </n-tag>
                      <span class="muted" style="font-size: 11px">{{ S.fmtClock(item.ts) }}</span>
                    </div>
                    <div class="entry-text">{{ item.reply || item.text || '（无内容）' }}</div>
                    <div class="entry-meta">
                      <span>{{ item.user && item.user.name || '—' }}</span>
                      <span v-if="item.channel_id">{{ S.groupLabel(item.channel_id) }}</span>
                      <span>{{ S.fmtMs(item.ms) }}</span>
                      <span v-if="item.rounds">{{ item.rounds }} 轮</span>
                      <span v-if="item.tools">工具 {{ item.tools }}</span>
                      <span v-if="item.tokens">{{ item.tokens }} tok</span>
                      <span v-if="item.images_in || item.images_out">图 {{ item.images_in }}/{{ item.images_out }}</span>
                      <span v-if="item.voice">语音</span>
                      <span v-if="item.error" style="color: var(--danger)">{{ item.error }}</span>
                    </div>
                  </div>
                  <n-button
                    v-if="list.length < total"
                    block
                    quaternary
                    size="small"
                    style="margin-top: 8px"
                    :loading="loading"
                    @click="loadMore"
                  >
                    加载更多（{{ list.length }}/{{ total }}）
                  </n-button>
                </div>
              </div>
            </div>
          </aside>

          <section class="split-main">
            <div v-if="!selected" class="empty-line" style="padding: 60px 20px">
              左边是每次回复的时间线。点开一条，能看到它收到什么、注入了什么上下文、调了哪些工具、最后发了什么。
            </div>
            <n-spin v-else-if="detailLoading" size="large" style="display: block; margin: 60px auto; width: 40px" />

            <div v-else-if="detail" class="stack">
              <n-card size="small">
                <template #header>
                  <div class="row">
                    <n-tag size="small" :bordered="false" :type="S.statusMeta(rec.status).type">
                      {{ rec.status_text || S.statusMeta(rec.status).label }}
                    </n-tag>
                    <n-tag size="small" :bordered="false" :type="S.modeMeta(rec.mode).type">
                      {{ S.modeMeta(rec.mode).label }}
                    </n-tag>
                    <span class="muted mono" style="font-size: 11.5px">{{ rec.id }}</span>
                  </div>
                </template>
                <dl class="kv-list">
                  <template v-for="row in headerRows" :key="row[0]">
                    <dt>{{ row[0] }}</dt><dd class="mono">{{ row[1] }}</dd>
                  </template>
                </dl>
                <div v-if="rec.notes && rec.notes.length" class="row row-wrap" style="margin-top: 8px">
                  <n-tag v-for="(note, index) in rec.notes" :key="index" size="tiny" :bordered="false" type="warning">{{ note }}</n-tag>
                </div>
                <div v-if="rec.error" class="probe-line err" style="margin-top: 8px">
                  {{ rec.error.type || '出错' }}：{{ rec.error.message || '' }}
                </div>
              </n-card>

              <n-card size="small" title="收到什么">
                <div class="stack" style="gap: 8px">
                  <pre class="code-block">{{ inbound.text || '（空消息）' }}</pre>
                  <div class="row row-wrap">
                    <n-tag size="tiny" :bordered="false">{{ inbound.chars || 0 }} 字</n-tag>
                    <n-tag v-if="inbound.voice" size="tiny" :bordered="false" type="info">语音</n-tag>
                    <n-tag v-if="inbound.has_image" size="tiny" :bordered="false" type="info">
                      图片 {{ inbound.image_count || 0 }} 张
                    </n-tag>
                    <n-tag v-for="target in inbound.at_target || []" :key="target" size="tiny" :bordered="false">@{{ target }}</n-tag>
                    <n-tag v-if="inbound.reference_id" size="tiny" :bordered="false">引用消息</n-tag>
                  </div>
                  <div v-if="inbound.images && inbound.images.length" class="muted mono" style="font-size: 11px">
                    <div v-for="(url, index) in inbound.images" :key="index" class="truncate" :title="url">{{ url }}</div>
                  </div>
                  <div v-if="inbound.quoted" class="probe-line">
                    <div class="muted" style="font-size: 11px">
                      引用 · {{ inbound.quoted.kind || '消息' }} · {{ inbound.quoted.sender || '—' }}
                    </div>
                    <div style="margin-top: 4px">{{ inbound.quoted.text || '（无文字）' }}</div>
                  </div>
                </div>
              </n-card>

              <n-card size="small" title="凭什么这么说">
                <div class="stack" style="gap: 10px">
                  <dl class="kv-list">
                    <template v-for="row in triggerRows" :key="row[0]">
                      <dt>{{ row[0] }}</dt><dd>{{ row[1] }}</dd>
                    </template>
                    <dt>历史</dt><dd>{{ context.history || 0 }} 条</dd>
                  </dl>
                  <n-collapse>
                    <n-collapse-item
                      v-for="block in contextBlocks"
                      :key="block.key"
                      :name="block.key"
                      :title="block.label + ' · ' + (block.text.length) + ' 字'"
                    >
                      <pre class="code-block">{{ block.text || '（没有注入）' }}</pre>
                    </n-collapse-item>
                  </n-collapse>
                  <div v-if="context.chars && Object.keys(context.chars).length" class="row row-wrap">
                    <n-tag v-for="(value, key) in context.chars" :key="key" size="tiny" :bordered="false">
                      {{ key }} {{ value }}
                    </n-tag>
                  </div>
                </div>
              </n-card>

              <n-card size="small" title="做了什么">
                <template #header-extra>
                  <div class="row">
                    <n-tag size="tiny" :bordered="false">{{ agent.rounds || 0 }} 轮</n-tag>
                    <n-tag v-if="agent.degraded" size="tiny" type="warning" :bordered="false">已降级</n-tag>
                    <n-tag v-if="agent.reason" size="tiny" type="error" :bordered="false">{{ agent.reason }}</n-tag>
                  </div>
                </template>
                <div class="stack" style="gap: 8px">
                  <div v-if="!llmCalls.length" class="empty-line">没有模型调用（未进入推理或直接跳过）。</div>
                  <div v-else class="call-table">
                    <div class="call-row call-head">
                      <span>轮</span><span>耗时</span><span>结束原因</span><span>输出</span><span>工具</span><span>tokens</span>
                    </div>
                    <template v-for="(call, index) in llmCalls" :key="index">
                      <div class="call-row">
                        <span class="mono">{{ call.stage === 'summary' ? '汇总' : call.round }}</span>
                        <span class="mono">{{ S.fmtMs(call.ms) }}</span>
                        <span>{{ call.finish_reason || call.finish || '—' }}</span>
                        <span class="mono">{{ call.text_chars }}{{ call.reasoning_chars ? ' + ' + call.reasoning_chars + ' 思考' : '' }}</span>
                        <span class="mono">{{ call.tool_calls }}</span>
                        <span class="mono">{{ call.total_tokens || 0 }}</span>
                      </div>
                      <div class="call-detail">
                        <dl class="kv-list">
                          <dt>模型</dt><dd class="mono">{{ call.model || '—' }}</dd>
                          <dt>端点</dt><dd class="mono">{{ call.endpoint || '—' }}</dd>
                          <dt>请求次数</dt><dd class="mono">{{ call.attempts || 1 }}{{ call.attempts > 1 ? '（含重试）' : '' }}</dd>
                          <dt>token</dt><dd class="mono">输入 {{ call.prompt_tokens || 0 }} · 输出 {{ call.completion_tokens || 0 }}</dd>
                        </dl>
                        <div v-if="call.request && Object.keys(call.request).length">
                          <div class="muted" style="font-size: 11px">请求参数</div>
                          <pre class="code-block" style="margin-top: 4px; max-height: 140px">{{ JSON.stringify(call.request, null, 2) }}</pre>
                        </div>
                        <div v-if="call.reasoning">
                          <div class="muted" style="font-size: 11px">思考</div>
                          <pre class="code-block" style="margin-top: 4px; max-height: 160px">{{ call.reasoning }}</pre>
                        </div>
                        <div v-if="call.text">
                          <div class="muted" style="font-size: 11px">返回</div>
                          <pre class="code-block" style="margin-top: 4px; max-height: 160px">{{ call.text }}</pre>
                        </div>
                        <div v-if="(call.requested_tools || []).length" class="row row-wrap">
                          <span class="muted" style="font-size: 11px">请求工具</span>
                          <n-tag v-for="name in call.requested_tools" :key="name" size="tiny" :bordered="false" type="info">{{ name }}</n-tag>
                        </div>
                      </div>
                    </template>
                  </div>

                  <div v-if="toolCalls.length" class="stack" style="gap: 6px">
                    <div class="muted" style="font-size: 12px">工具调用 {{ toolCalls.length }} 次</div>
                    <div v-for="(call, index) in toolCalls" :key="index" class="tool-call">
                      <div class="row row-wrap">
                        <n-tag size="tiny" :bordered="false" :type="call.ok ? 'success' : 'error'">
                          {{ call.ok ? '成功' : '失败' }}
                        </n-tag>
                        <span class="mono" style="font-size: 12px">{{ call.server }}.{{ call.original_name }}</span>
                        <span class="muted" style="font-size: 11px">第 {{ call.round }} 轮 · {{ S.fmtMs(call.ms) }} · {{ call.chars }} 字</span>
                      </div>
                      <div v-if="call.error" class="muted" style="font-size: 11.5px; margin-top: 3px">{{ call.error }}</div>
                      <pre v-if="call.arguments && Object.keys(call.arguments).length" class="code-block" style="margin-top: 6px; max-height: 160px">{{ JSON.stringify(call.arguments, null, 2) }}</pre>
                      <pre v-if="call.preview" class="code-block" style="margin-top: 6px; max-height: 160px">{{ call.preview }}</pre>
                    </div>
                  </div>
                </div>
              </n-card>

              <n-card size="small" title="最后发了什么">
                <template #header-extra>
                  <div class="row row-wrap">
                    <n-tag v-for="chip in outboundChips" :key="chip" size="tiny" :bordered="false">{{ chip }}</n-tag>
                  </div>
                </template>
                <div class="stack" style="gap: 8px">
                  <pre class="code-block">{{ outbound.text || '（没有发出内容）' }}</pre>
                  <div v-if="outbound.chunks && outbound.chunks.length > 1" class="stack" style="gap: 4px">
                    <div class="muted" style="font-size: 11.5px">分 {{ outbound.chunks.length }} 条发出</div>
                    <div v-for="(chunk, index) in outbound.chunks" :key="index" class="probe-line">
                      <span class="muted mono" style="font-size: 10.5px">{{ index + 1 }}</span>
                      <span style="margin-left: 8px">{{ chunk }}</span>
                    </div>
                  </div>
                  <div v-if="outbound.buttons && outbound.buttons.length" class="row row-wrap">
                    <n-tag v-for="(button, index) in outbound.buttons" :key="index" size="tiny" :bordered="false">
                      {{ button.label || button.text || button.id || '按钮' }}
                    </n-tag>
                  </div>
                </div>
              </n-card>

              <n-card v-if="stages.length" size="small" title="分段耗时">
                <div class="call-table">
                  <div v-for="(stage, index) in stages" :key="index" class="call-row" style="grid-template-columns: 1fr 90px">
                    <span>{{ stage.stage || stage.name || '—' }}</span>
                    <span class="mono">{{ S.fmtMs(stage.ms || 0) }}</span>
                  </div>
                </div>
              </n-card>
            </div>
          </section>
        </div>
      </div>
    `,
  };

  S.views = S.views || {};
  S.views.records = StRecordsView;
})();
