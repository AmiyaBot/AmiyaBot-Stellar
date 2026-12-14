/* ==========================================================================
   回复记录：左侧时间线 + 右侧链路详情。
   这一页是**排障台**，不是汇报页：默认答案不是「它说了什么」，而是
   「第几步、拿到了什么、为什么走了这一支」。详情区是一个独立组件
   （`record_detail.js`），「群聊管理 → 聊天记录」的抽屉复用的就是它。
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

      async function loadList() {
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
          if (!document.hidden && !selected.value) loadList();
        }, 5000);
      });
      onBeforeUnmount(() => {
        window.clearInterval(timer);
        window.clearTimeout(debounce);
      });

      return {
        list, total, enabled, capacity, file, loading, error, selected, detail, detailLoading,
        filters, statusOptions, modeOptions, channelOptions,
        loadList, loadMore, open, refresh, clearAll,
        S, store,
      };
    },
    template: `
      <div class="view">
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
                    <div class="entry-text">{{ item.text || '（无内容）' }}</div>
                    <div v-if="item.reply" class="entry-reply">{{ item.reply }}</div>
                    <div class="entry-meta">
                      <span>{{ item.user && item.user.name || '—' }}</span>
                      <span v-if="item.channel_id">{{ S.groupLabel(item.channel_id) }}</span>
                      <span>{{ S.fmtMs(item.ms) }}</span>
                      <span v-if="item.trace">{{ item.trace }} 事件</span>
                      <span v-if="item.warnings" style="color: var(--warn)">{{ item.warnings }} 警告</span>
                      <span v-if="item.last_stage" class="mono">停在 {{ item.last_stage }}</span>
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
              左边是每次回复的时间线。点开一条，能看到从收到消息到发出回复的每一步：判定、上下文、模型请求与原始返回、工具入参与结果、后处理与逐条发送。
            </div>
            <n-spin v-else-if="detailLoading" size="large" style="display: block; margin: 60px auto; width: 40px" />
            <st-record-detail v-else-if="detail" :record="detail" />
          </section>
        </div>
      </div>
    `,
  };

  S.views = S.views || {};
  S.views.records = StRecordsView;
})();
