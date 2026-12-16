/* 插件管理页：按服务端权重倒序展示卡片，支持上传加载、启停、配置与卸载。 */
(() => {
  "use strict";

  const { ref, reactive, computed, onMounted, onBeforeUnmount } = Vue;
  const S = window.Stellar;
  const STATE_META = {
    loaded: { label: "已加载", type: "success" },
    disabled: { label: "已禁用", type: "default" },
    failed: { label: "失败", type: "error" },
    missing_dependency: { label: "缺依赖", type: "warning" },
  };
  const SOURCE_LABEL = {
    "legacy-source": "源码目录",
    "legacy-zip": "扫描包",
    upload: "上传包",
  };

  S.views = S.views || {};
  S.views.plugins = {
    name: "StPluginsView",
    setup() {
      const items = ref([]);
      const available = ref(true);
      const reason = ref("");
      const loading = ref(false);
      const busy = ref(false);
      const error = ref("");
      const fileInput = ref(null);
      const logoFailed = reactive({});
      const conflict = reactive({ open: false, pluginId: "", file: null });
      const detail = reactive({
        open: false,
        item: null,
        cfgLoading: false,
        cfgSaving: false,
        cfgText: "",
        cfgError: "",
      });
      let disposed = false;

      async function load() {
        loading.value = true;
        try {
          const { data } = await S.request("/api/plugins");
          if (disposed) return;
          if (!data.ok) throw new Error(data.message || "读取失败");
          available.value = Boolean(data.available);
          reason.value = data.reason || "";
          items.value = data.items || [];
          error.value = "";
        } catch (err) {
          if (!disposed) error.value = String(err);
        } finally {
          if (!disposed) loading.value = false;
        }
      }

      const loadedCount = computed(() => items.value.filter((item) => item.state === "loaded").length);
      const failedCount = computed(
        () => items.value.filter((item) => item.state === "failed" || item.state === "missing_dependency").length,
      );

      const stateMeta = (state) => STATE_META[state] || { label: state || "未知", type: "default" };
      const sourceLabel = (src) => SOURCE_LABEL[src] || src || "未知来源";
      const initialChar = (item) => ((item.name || item.plugin_id || "P").trim()[0] || "P").toUpperCase();
      const logoUrl = (id) => `/api/plugins/logo/${encodeURIComponent(id)}?token=${encodeURIComponent(S.store.token)}`;

      function onLogoError(id) {
        logoFailed[id] = true;
      }

      async function submitUpload(file, replace) {
        if (!file || busy.value) return;
        busy.value = true;
        try {
          const body = new FormData();
          body.append("file", file);
          const qs = replace ? "?replace=1" : "";
          const { status, data } = await S.request(`/api/plugins/upload${qs}`, { method: "POST", body });
          if (status === 409 && data.conflict) {
            conflict.pluginId = data.plugin_id || "";
            conflict.file = file;
            conflict.open = true;
            return;
          }
          if (!data.ok) {
            S.toast("插件加载失败", "error", data.message || "");
            return;
          }
          conflict.open = false;
          conflict.file = null;
          S.toast("插件已加载", "success", data.plugin?.name || "");
          await load();
        } catch (err) {
          S.toast("插件加载失败", "error", String(err));
        } finally {
          busy.value = false;
        }
      }

      function onFileChange(event) {
        const file = (event.target.files || [])[0] || null;
        event.target.value = "";
        if (!file) return;
        if (file.size > 32 * 1024 * 1024) {
          S.toast("插件压缩包超过 32 MiB 上限", "error");
          return;
        }
        submitUpload(file, false);
      }

      async function confirmReplace() {
        const file = conflict.file;
        conflict.open = false;
        await submitUpload(file, true);
      }

      async function togglePlugin(item, enabled) {
        if (busy.value) return;
        busy.value = true;
        try {
          const { data } = await S.request("/api/plugins/toggle", {
            method: "POST",
            body: JSON.stringify({ plugin_id: item.plugin_id, enabled }),
          });
          if (!data.ok) {
            S.toast("操作失败", "error", data.message || "");
          } else {
            S.toast(enabled ? "插件已启用" : "插件已禁用", "success");
          }
          await load();
          if (detail.open && detail.item && detail.item.plugin_id === item.plugin_id) {
            detail.item = items.value.find((entry) => entry.plugin_id === item.plugin_id) || detail.item;
          }
        } catch (err) {
          S.toast("操作失败", "error", String(err));
        } finally {
          busy.value = false;
        }
      }

      async function uninstallPlugin(pluginId) {
        if (busy.value) return;
        busy.value = true;
        try {
          const { data } = await S.request("/api/plugins/uninstall", {
            method: "POST",
            body: JSON.stringify({ plugin_id: pluginId }),
          });
          if (!data.ok) {
            S.toast("卸载失败", "error", data.message || "");
            return;
          }
          detail.open = false;
          S.toast("插件已卸载", "success");
          await load();
        } catch (err) {
          S.toast("卸载失败", "error", String(err));
        } finally {
          busy.value = false;
        }
      }

      async function openDetail(item) {
        detail.item = item;
        detail.cfgText = "";
        detail.cfgError = "";
        detail.open = true;
        detail.cfgLoading = true;
        try {
          const { data } = await S.request(`/api/plugins/config/${encodeURIComponent(item.plugin_id)}`);
          if (data.ok) detail.cfgText = data.text || "";
          else detail.cfgError = data.message || "无法读取配置";
        } catch (err) {
          detail.cfgError = String(err);
        } finally {
          detail.cfgLoading = false;
        }
      }

      async function savePluginConfig() {
        if (!detail.item || detail.cfgSaving) return;
        detail.cfgSaving = true;
        try {
          const { data } = await S.request("/api/plugins/config", {
            method: "POST",
            body: JSON.stringify({ plugin_id: detail.item.plugin_id, text: detail.cfgText }),
          });
          if (!data.ok) {
            S.toast("保存失败", "error", data.message || "");
            return;
          }
          S.toast("插件配置已保存", "success");
        } catch (err) {
          S.toast("保存失败", "error", String(err));
        } finally {
          detail.cfgSaving = false;
        }
      }

      onMounted(load);
      onBeforeUnmount(() => { disposed = true; });

      return {
        S, items, available, reason, loading, busy, error, fileInput, logoFailed, conflict, detail,
        loadedCount, failedCount, stateMeta, sourceLabel, initialChar, logoUrl,
        load, onLogoError, onFileChange, confirmReplace, togglePlugin, uninstallPlugin, openDetail, savePluginConfig,
      };
    },
    template: `
      <div class="view">
        <div class="page-head">
          <div class="sticker-stats">
            <span class="sticker-stat-pill">已加载 <strong class="num">{{ loadedCount }}</strong></span>
            <span v-if="failedCount" class="sticker-stat-pill">异常 <strong class="num">{{ failedCount }}</strong></span>
            <span class="sticker-stat-pill">总计 <strong class="num">{{ items.length }}</strong></span>
          </div>
          <div class="page-head-actions">
            <n-button quaternary size="small" :loading="loading" @click="load">立即刷新</n-button>
            <template v-if="available">
              <input ref="fileInput" type="file" accept=".zip" hidden @change="onFileChange" />
              <n-button type="primary" size="small" :loading="busy" @click="fileInput.click()">添加插件</n-button>
            </template>
          </div>
        </div>
        <n-alert v-if="error" type="error" :bordered="false">{{ error }} <n-button text type="primary" @click="load">重试</n-button></n-alert>
        <n-alert v-if="!available" type="info" :bordered="false">{{ reason }}</n-alert>
        <div v-if="available" class="view-scroll">
          <n-spin :show="loading">
            <div v-if="items.length" class="plugin-grid">
              <article v-for="item in items" :key="item.plugin_id + ':' + item.path" class="plugin-card" @click="openDetail(item)">
                <div class="plugin-card-head">
                  <div class="plugin-logo-wrap">
                    <img
                      v-if="item.has_logo && !logoFailed[item.plugin_id]"
                      class="plugin-logo"
                      :src="logoUrl(item.plugin_id)"
                      :alt="item.name || item.plugin_id"
                      loading="lazy"
                      @error="onLogoError(item.plugin_id)"
                    />
                    <span v-else class="plugin-logo-fallback">{{ initialChar(item) }}</span>
                  </div>
                  <div class="plugin-title-col">
                    <div class="plugin-title-row">
                      <strong class="plugin-name truncate">{{ item.name || item.plugin_id }}</strong>
                      <span class="plugin-version mono">v{{ item.version }}</span>
                    </div>
                    <div class="plugin-badges">
                      <n-tag size="small" type="info" :bordered="false" title="插件权重，数值越大越优先">权重 {{ item.priority }}</n-tag>
                      <n-tag v-if="item.plugin_type" size="small" :bordered="false">{{ item.plugin_type }}</n-tag>
                      <n-tag size="small" :type="stateMeta(item.state).type" :bordered="false">{{ stateMeta(item.state).label }}</n-tag>
                    </div>
                  </div>
                  <div v-if="item.state === 'loaded' || item.state === 'disabled'" @click.stop>
                    <n-switch
                      size="small"
                      :value="item.state === 'loaded'"
                      :disabled="busy"
                      @update:value="togglePlugin(item, $event)"
                    />
                  </div>
                </div>
                <p class="plugin-desc">{{ item.description || '暂无简介' }}</p>
                <div v-if="item.error" class="plugin-error">{{ item.error }}</div>
                <div class="plugin-meta muted">
                  <span class="mono truncate">{{ item.plugin_id }}</span>
                  <span>{{ sourceLabel(item.source) }} · 处理器 {{ item.handler_count }} · 命中 {{ S.fmtNumber(item.handled_count || 0) }}</span>
                </div>
              </article>
            </div>
            <div v-else class="empty-line">暂无插件，可点击右上角「添加插件」上传 zip 包</div>
          </n-spin>
        </div>

        <n-modal v-model:show="conflict.open" preset="card" title="插件已存在" style="width: min(440px, calc(100vw - 32px))" :mask-closable="!busy">
          <p>插件 <strong class="mono">{{ conflict.pluginId }}</strong> 已安装，是否用新包替换当前版本？</p>
          <template #footer>
            <div class="row" style="justify-content: flex-end">
              <n-button :disabled="busy" @click="conflict.open = false">取消</n-button>
              <n-button type="primary" :loading="busy" @click="confirmReplace">确认替换</n-button>
            </div>
          </template>
        </n-modal>

        <n-modal v-model:show="detail.open" preset="card" :title="(detail.item && (detail.item.name || detail.item.plugin_id)) || '插件详情'" style="width: min(680px, calc(100vw - 32px))">
          <template v-if="detail.item">
            <div class="plugin-detail-meta">
              <div><span class="muted">ID：</span><span class="mono">{{ detail.item.plugin_id }}</span></div>
              <div><span class="muted">版本：</span><span class="mono">v{{ detail.item.version }}</span></div>
              <div><span class="muted">权重：</span><span>{{ detail.item.priority }}（数值越大越优先）</span></div>
              <div><span class="muted">来源：</span><span>{{ sourceLabel(detail.item.source) }}</span></div>
              <div class="plugin-detail-path"><span class="muted">路径：</span><span class="mono">{{ detail.item.path || '-' }}</span></div>
            </div>
            <n-alert v-if="detail.item.error" type="error" :bordered="false" style="margin: 10px 0">{{ detail.item.error }}</n-alert>
            <n-tabs type="line" animated>
              <n-tab-pane name="doc" tab="说明文档">
                <pre class="plugin-doc-pre">{{ detail.item.document || detail.item.instruction || detail.item.description || '暂无说明文档' }}</pre>
              </n-tab-pane>
              <n-tab-pane name="config" tab="插件配置">
                <n-spin :show="detail.cfgLoading">
                  <n-alert v-if="detail.cfgError" type="warning" :bordered="false" style="margin-bottom: 8px">{{ detail.cfgError }}</n-alert>
                  <n-input
                    v-model:value="detail.cfgText"
                    type="textarea"
                    :autosize="{ minRows: 8, maxRows: 16 }"
                    class="mono"
                    placeholder="暂无独立配置文件（可在保存后创建）"
                  />
                  <div class="row" style="justify-content: flex-end; margin-top: 10px">
                    <n-button type="primary" size="small" :loading="detail.cfgSaving" @click="savePluginConfig">保存配置</n-button>
                  </div>
                </n-spin>
              </n-tab-pane>
            </n-tabs>
          </template>
          <template #footer>
            <div class="row-between">
              <div>
                <n-popconfirm v-if="detail.item && detail.item.source === 'upload'" @positive-click="uninstallPlugin(detail.item.plugin_id)">
                  <template #trigger><n-button type="error" quaternary size="small" :disabled="busy">卸载插件</n-button></template>
                  确定卸载并删除该上传插件包？
                </n-popconfirm>
              </div>
              <n-button size="small" @click="detail.open = false">关闭</n-button>
            </div>
          </template>
        </n-modal>
      </div>
    `,
  };
})();
