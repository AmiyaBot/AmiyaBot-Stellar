/* ==========================================================================
   学习档案：群知识库（kb）与群风格（style）。
   两页同一个骨架——左群列表、右详情、可重置——差异只在详情怎么画。
   数据来自运行中的组件内存（snapshot），不是重新读盘；不自动轮询。
   ========================================================================== */

(() => {
  "use strict";

  const { ref, reactive, computed, onMounted, watch } = Vue;
  const S = window.Stellar;
  const store = S.store;

  function makeArchiveView(kind) {
    const isKb = kind === "kb";
    const path = isKb ? "/api/kb" : "/api/style";
    const resetPath = isKb ? "/api/kb/reset" : "/api/style/reset";

    return {
      name: isKb ? "StKnowledgeView" : "StStyleView",
      setup() {
        const snap = ref(null);
        const available = ref(true);
        const reason = ref("");
        const loading = ref(false);
        const error = ref("");
        const selected = ref("");
        const notes = ref([]);
        const notesLoading = ref(false);

        async function load(group = "") {
          loading.value = true;
          try {
            const suffix = group ? `?group=${encodeURIComponent(group)}` : "";
            const { data } = await S.request(`${path}${suffix}`);
            if (!data.available) {
              available.value = false;
              reason.value = data.reason || "没有装配这个组件";
              return;
            }
            available.value = true;
            snap.value = data.data || {};
            if (group && data.data?.detail) notes.value = data.data.detail.notes || [];
            S.needGroupNames((snap.value.groups || []).map((item) => item.group_id));
            if (!selected.value && (snap.value.groups || []).length) {
              selected.value = snap.value.groups[0].group_id;
              if (isKb) loadNotes(selected.value);
            }
            error.value = "";
          } catch (err) {
            error.value = String(err);
          } finally {
            loading.value = false;
          }
        }

        async function loadNotes(group) {
          if (!isKb || !group) return;
          notesLoading.value = true;
          try {
            const { data } = await S.request(`/api/kb?group=${encodeURIComponent(group)}`);
            notes.value = data.data?.detail?.notes || [];
          } catch (err) {
            notes.value = [];
          } finally {
            notesLoading.value = false;
          }
        }

        function select(group) {
          selected.value = group;
          if (isKb) loadNotes(group);
        }

        async function reset(group) {
          const { data } = await S.request(resetPath, {
            method: "POST",
            body: JSON.stringify({ group_id: group }),
          });
          if (!data.ok) return S.toast("重置失败", "error", data.message);
          S.toast(isKb ? "已忘掉这个群的记忆" : "已忘掉这个群的风格", "success");
          await load();
          if (isKb) await loadNotes(selected.value);
        }

        onMounted(() => load());

        const data = computed(() => snap.value || {});
        const groups = computed(() => data.value.groups || []);
        const config = computed(() => data.value.config || {});
        const stats = computed(() => data.value.stats || {});
        const enabled = computed(() => data.value.enabled !== false);

        const current = computed(() => groups.value.find((item) => item.group_id === selected.value) || groups.value[0] || null);

        const kpis = computed(() => {
          const st = stats.value;
          if (isKb) {
            const distilled = groups.value.reduce((sum, item) => sum + (item.distilled || 0), 0);
            return [
              { label: "群", value: String(st.groups || 0), sub: `最多保留 ${config.value.max_groups ?? "—"} 个群` },
              { label: "记忆", value: String(st.notes || 0), sub: `每群最多 ${config.value.max_notes ?? "—"} 条 · 留 ${config.value.max_age_days ?? "—"} 天` },
              { label: "已观察", value: S.fmtNumber(st.messages_seen || 0), sub: `每 ${config.value.distill_every ?? "—"} 条归纳一次` },
              {
                label: "归纳",
                value: String(distilled),
                sub: `本次进程 ${st.distill_count || 0} 次${st.failure_count ? ` · 失败 ${st.failure_count}` : ""}`,
              },
            ];
          }
          return [
            { label: "群", value: String(st.groups || 0), sub: `最多保留 ${config.value.max_groups ?? "—"} 个群` },
            { label: "可注入", value: String(st.injectable || 0), sub: "已过观察期" },
            { label: "观察中", value: String(st.watching || 0), sub: `满 ${config.value.min_messages ?? "—"} 条进表层` },
            {
              label: "归纳",
              value: String(st.distill_count || 0),
              sub: `本次进程${st.failure_count ? ` · 失败 ${st.failure_count}` : ""}`,
            },
          ];
        });

        const subtitle = computed(() => {
          if (!available.value) return reason.value;
          const st = stats.value;
          if (isKb) return `${st.groups || 0} 个群 · ${st.notes || 0} 条记忆 · 观察 ${S.fmtNumber(st.messages_seen || 0)} 条消息`;
          return `${st.groups || 0} 个群 · ${st.injectable || 0} 个已过观察期 · ${st.watching || 0} 个还在看`;
        });

        // ---------------------------------------------------------- 风格派生

        const levelPercent = computed(() => {
          const item = current.value;
          if (!item) return 0;
          if (item.level >= 2) return 100;
          const total = item.level === 0 ? config.value.min_messages : config.value.full_after_messages;
          if (!total) return 0;
          return Math.min(100, Math.round((item.messages_seen / total) * 100));
        });

        const levelGap = computed(() => {
          const item = current.value;
          if (!item || item.level >= 2) return "";
          const target = item.next_level_at || 0;
          if (!target) return "";
          return `距下一档还差 ${Math.max(0, target - item.messages_seen)} 条`;
        });

        const surfaceRows = computed(() => {
          const surface = current.value?.surface || {};
          const labels = {
            avg_chars: "平均字数",
            short_ratio: "短句比例",
            emoji_ratio: "表情比例",
            split_ratio: "分条比例",
            question_ratio: "问句比例",
            exclaim_ratio: "感叹比例",
          };
          return Object.entries(surface).map(([key, value]) => ({
            label: labels[key] || key,
            value: typeof value === "number" ? (value <= 1 ? `${Math.round(value * 100)}%` : value.toFixed(1)) : String(value),
          }));
        });

        const traitBuckets = computed(() => {
          const traits = current.value?.traits || {};
          const labels = { address: "称呼", catchphrase: "口头语", tone: "语气", topic: "话题" };
          return Object.entries(traits).map(([key, items]) => ({
            key,
            label: labels[key] || key,
            items: items || [],
          }));
        });

        const noteCount = computed(() => notes.value.length);

        return {
          kind, isKb, snap, available, reason, loading, error, selected, notes, notesLoading,
          data, groups, config, stats, enabled, current, kpis, subtitle,
          levelPercent, levelGap, surfaceRows, traitBuckets, noteCount,
          load, loadNotes, select, reset,
          S, store,
          refresh: () => load(selected.value),
        };
      },
      template: `
        <div class="stack">
          <div class="page-head">
            <div>
              <p v-if="available" style="margin: 0">{{ subtitle }}</p>
              <p v-else style="margin: 0">{{ reason }}</p>
            </div>
            <div class="page-head-actions">
              <span class="muted" style="font-size: 12px">归纳在后台完成，需要时刷新</span>
              <n-button quaternary size="small" :loading="loading" @click="refresh">立即刷新</n-button>
            </div>
          </div>

          <n-alert v-if="error" type="error" :bordered="false">{{ error }}</n-alert>

          <n-alert v-if="!available" type="info" :bordered="false">
            {{ reason }}。这一页读的是运行中的组件内存，救援模式或功能关闭时就是空的。
          </n-alert>

          <template v-else>
            <n-alert v-if="!enabled" type="warning" :bordered="false">
              {{ isKb ? 'groupkb.enabled = false' : 'style.enabled = false' }}：整段关掉后不采样、不调用、也不注入。
            </n-alert>

            <div class="kpi-grid">
              <div v-for="item in kpis" :key="item.label" class="kpi-card">
                <div class="kpi-label">{{ item.label }}</div>
                <div class="kpi-value">{{ item.value }}</div>
                <div class="kpi-sub" :title="item.sub">{{ item.sub }}</div>
              </div>
            </div>

            <div v-if="!groups.length" class="empty-line" style="padding: 40px 20px">
              {{ isKb
                ? '还没有任何群记忆。等群里聊起来、攒够条数，它会在这里总结出第一条。'
                : '还没有任何群风格档案。先在群里聊几句，观察期满后这里会出现第一份。' }}
            </div>

            <div v-else class="split">
              <aside class="split-side">
                <div class="muted" style="font-size: 11.5px; margin-bottom: 8px">
                  {{ groups.length }} 个群 · {{ isKb ? (data.dir || '仅内存') : (data.dir || '仅内存') }}
                </div>
                <div class="list-scroll">
                  <div
                    v-for="group in groups"
                    :key="group.group_id"
                    class="entry"
                    :class="{ 'is-active': current && group.group_id === current.group_id }"
                    @click="select(group.group_id)"
                  >
                    <div class="entry-head">
                      <span style="font-weight: 560; font-size: 13px">{{ S.groupLabel(group.group_id) }}</span>
                      <n-tag v-if="isKb" size="tiny" :bordered="false">{{ group.note_count }} 条</n-tag>
                      <n-tag v-else size="tiny" :bordered="false" :type="group.level >= 2 ? 'success' : group.level === 1 ? 'info' : 'default'">
                        {{ group.level_text }}
                      </n-tag>
                    </div>
                    <div class="entry-meta">
                      <span>{{ S.fmtNumber(group.messages_seen) }} 条消息</span>
                      <span>归纳 {{ group.distilled }} 次</span>
                      <span v-if="group.pending">待归纳 {{ group.pending }}</span>
                      <span v-if="group.inflight" style="color: var(--accent-strong)">归纳中</span>
                    </div>
                  </div>
                </div>
              </aside>

              <section class="split-main">
                <div v-if="!current" class="empty-line">选一个群</div>
                <div v-else class="stack">
                  <n-card size="small">
                    <template #header>
                      <div class="row">
                        <span style="font-weight: 620">{{ S.groupLabel(current.group_id) }}</span>
                        <n-tag v-if="!isKb" size="tiny" :bordered="false">{{ current.level_text }}</n-tag>
                        <n-tag v-if="current.inflight" size="tiny" type="info" :bordered="false">归纳中</n-tag>
                      </div>
                    </template>
                    <template #header-extra>
                      <div class="row">
                        <n-popconfirm @positive-click="reset(current.group_id)">
                          <template #trigger>
                            <n-button size="tiny" quaternary type="error">{{ isKb ? '忘掉这个群' : '忘掉这个群' }}</n-button>
                          </template>
                          {{ isKb
                            ? '清空这个群的全部记忆？等价于群里发 /memory reset，不可撤销。'
                            : '清空这个群学到的风格？等价于群里发 /style reset，不可撤销。' }}
                        </n-popconfirm>
                      </div>
                    </template>
                    <dl class="kv-list">
                      <dt>消息</dt><dd>{{ S.fmtNumber(current.messages_seen) }} 条</dd>
                      <dt>归纳</dt><dd>{{ current.distilled }} 次</dd>
                      <template v-if="isKb">
                        <dt>记忆</dt><dd>{{ current.note_count }} 条</dd>
                      </template>
                      <template v-else>
                        <dt>档位</dt><dd>{{ current.level_text }}（{{ current.level }}/2）</dd>
                      </template>
                      <template v-if="current.pending">
                        <dt>待归纳</dt><dd>{{ current.pending }} 条</dd>
                      </template>
                      <dt>更新时间</dt><dd>{{ current.updated_at ? S.fmtClock(current.updated_at) : '—' }}</dd>
                    </dl>

                    <div v-if="!isKb" class="level-progress" style="margin-top: 12px">
                      <n-progress
                        type="line"
                        :percentage="levelPercent"
                        :height="8"
                        :show-indicator="false"
                        :color="current.level >= 2 ? 'var(--mint)' : 'var(--accent)'"
                      />
                      <div class="muted" style="font-size: 11.5px">
                        <span v-if="current.level >= 2">已到最高档：称呼与口癖都会进注入块</span>
                        <span v-else>{{ levelGap }}（{{ current.messages_seen }} / {{ current.level === 0 ? config.min_messages : config.full_after_messages }} 条）</span>
                      </div>
                    </div>
                  </n-card>

                  <!-- 群知识库：记忆条目 -->
                  <template v-if="isKb">
                    <n-spin v-if="notesLoading" size="large" style="display: block; margin: 30px auto; width: 30px" />
                    <n-card v-else size="small" :title="'记忆条目 · ' + noteCount + ' 条'">
                      <div v-if="!notes.length" class="empty-line">
                        这个群还没有归纳出记忆。一段对话至少 {{ config.min_messages || '若干' }} 条才会总结出一条。
                      </div>
                      <div v-else class="stack" style="gap: 10px">
                        <div v-for="note in notes" :key="note.note_id" class="note-card">
                          <div class="row-between">
                            <div style="font-weight: 600; font-size: 13px">{{ note.title || '（无标题）' }}</div>
                            <span class="muted" style="font-size: 11px">
                              {{ S.fmtClock(note.start_at) }} — {{ S.fmtClock(note.end_at) }}
                            </span>
                          </div>
                          <div style="margin-top: 5px; font-size: 12.5px">{{ note.summary }}</div>
                          <ul v-if="note.points && note.points.length" class="note-points">
                            <li v-for="(point, index) in note.points" :key="index">{{ point }}</li>
                          </ul>
                          <div class="row row-wrap" style="margin-top: 6px">
                            <n-tag v-for="word in note.keywords || []" :key="word" size="tiny" :bordered="false">{{ word }}</n-tag>
                            <span v-if="note.speakers && note.speakers.length" class="muted" style="font-size: 11px">
                              发言者 {{ note.speakers.join('、') }}
                            </span>
                            <span v-if="note.messages" class="muted" style="font-size: 11px">覆盖 {{ note.messages }} 条</span>
                          </div>
                        </div>
                      </div>
                    </n-card>
                  </template>

                  <!-- 群风格：表层统计 + 特征 + 注入文本 -->
                  <template v-else>
                    <n-card size="small" title="表层统计">
                      <div v-if="!surfaceRows.length" class="empty-line">还没有统计：观察期的消息不进表层。</div>
                      <div v-else class="surface-grid">
                        <div v-for="row in surfaceRows" :key="row.label">
                          <span class="muted" style="font-size: 11px; display: block">{{ row.label }}</span>
                          <span class="mono">{{ row.value }}</span>
                        </div>
                      </div>
                    </n-card>

                    <n-card size="small" title="特征权重">
                      <div class="stack" style="gap: 10px">
                        <div v-for="bucket in traitBuckets" :key="bucket.key">
                          <div class="muted" style="font-size: 11.5px; margin-bottom: 4px">{{ bucket.label }}</div>
                          <div v-if="!bucket.items.length" class="muted" style="font-size: 12px">—</div>
                          <div v-else class="trait-row">
                            <n-tag v-for="item in bucket.items" :key="item.value" size="small" :bordered="false">
                              {{ item.value }}
                              <span class="trait-weight">{{ item.weight }}</span>
                            </n-tag>
                          </div>
                        </div>
                      </div>
                    </n-card>

                    <n-card size="small" title="此刻会注入的那段文本">
                      <template #header-extra>
                        <span class="muted" style="font-size: 11px">「为什么它说话变味了」看这里</span>
                      </template>
                      <pre class="code-block tall">{{ current.block || '（观察期不注入）' }}</pre>
                    </n-card>
                  </template>
                </div>
              </section>
            </div>
          </template>
        </div>
      `,
    };
  }

  S.views = S.views || {};
  S.views.kb = makeArchiveView("kb");
  S.views.style = makeArchiveView("style");
})();
