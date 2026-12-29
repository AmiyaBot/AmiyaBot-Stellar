/* ==========================================================================
   模型配置：平级模型列表 + 角色配置预设。
   每个模型各自维护密钥；角色配置预设选择模型并配置超量降级。
   群/私聊怎么绑定角色预设，在「群聊管理 / 单聊管理」页。
   密钥不回显：留空 = 保持原值，点「清除」才写空。
   ========================================================================== */

(() => {
  "use strict";

  const { ref, reactive, computed, onMounted } = Vue;
  const S = window.Stellar;

  const PROVIDERS = [
    { label: "OpenAI", value: "openai" },
    { label: "Anthropic", value: "anthropic" },
    { label: "Responses", value: "responses" },
    { label: "Gemini", value: "gemini" },
  ];

  const DEFAULT_BASE_URLS = {
    openai: "https://api.openai.com/v1",
    anthropic: "https://api.anthropic.com/v1",
    responses: "https://api.openai.com/v1",
    gemini: "https://generativelanguage.googleapis.com/v1beta",
  };

  const EXTRA_ROLE_LABELS = {
    downgrade: "超量降级",
    learn_profile: "表情包打标",
    profile: "视频理解",
  };

  function fieldVisible(field, llm) {
    if (!field.show_if) return true;
    const parts = String(field.show_if.path || "").split(".");
    const key = parts[parts.length - 1];
    return String(llm?.[key] || "") === String(field.show_if.value || "");
  }

  function providerLabel(value) {
    const hit = PROVIDERS.find((item) => item.value === value);
    return hit ? hit.label : value || "—";
  }

  function probeDetail(data) {
    if (!data) return "";
    if (data.ok) {
      const bits = [];
      if (data.model) bits.push(data.model);
      if (data.latency_ms) bits.push(`${data.latency_ms} ms`);
      if (data.endpoint) bits.push(data.endpoint);
      return bits.join(" · ");
    }
    return [data.message, data.hint].filter(Boolean).join(" · ") || "连接失败";
  }

  // 弹窗里的单个字段：kind 决定控件，与系统配置页同一套形状
  const StProfileField = {
    name: "StProfileField",
    props: { field: { type: Object, required: true }, llm: { type: Object, required: true } },
    setup(props) {
      const value = computed(() => props.llm[props.field.key]);
      const set = (next) => {
        props.llm[props.field.key] = next;
      };
      const mono = computed(() => (props.field.mono ? { fontFamily: "var(--mono)" } : {}));
      const options = computed(() => {
        if (props.field.key === "provider") return PROVIDERS;
        return (props.field.options || []).map((item, index) => ({
          value: item,
          label: item === "" ? "默认" : (props.field.option_labels || [])[index] || item,
        }));
      });
      const number = computed(() => {
        const raw = value.value;
        if (raw === "" || raw === null || raw === undefined) return null;
        const parsed = Number(raw);
        return Number.isFinite(parsed) ? parsed : null;
      });
      const precision = computed(() => {
        const step = props.field.step;
        if (!step || props.field.kind === "int") return 0;
        const text = String(step);
        const dot = text.indexOf(".");
        return dot < 0 ? 0 : text.length - dot - 1;
      });
      const placeholder = computed(() => {
        if (props.field.key === "base_url") {
          return DEFAULT_BASE_URLS[props.llm.provider] || props.field.placeholder || "";
        }
        return props.field.placeholder || "";
      });
      return { value, set, mono, options, number, precision, placeholder };
    },
    template: `
      <n-form-item :label="field.label" :show-feedback="Boolean(field.help)" :feedback="field.help || undefined">
        <n-switch v-if="field.kind === 'bool'" :value="Boolean(value)" @update:value="set" />
        <n-input-number
          v-else-if="field.kind === 'int' || field.kind === 'float'"
          :value="number"
          :min="field.min ?? undefined"
          :max="field.max ?? undefined"
          :step="field.step || (field.kind === 'int' ? 1 : 0.1)"
          :precision="precision"
          :show-button="false"
          style="width: 100%"
          @update:value="(v) => { if (v !== null) set(v); }"
        />
        <n-select
          v-else-if="field.kind === 'select'"
          :value="value === null || value === undefined ? '' : String(value)"
          :options="options"
          @update:value="set"
        />
        <n-input
          v-else
          :value="value === null || value === undefined ? '' : String(value)"
          :placeholder="placeholder"
          :style="mono"
          spellcheck="false"
          autocomplete="off"
          @update:value="set"
        />
      </n-form-item>
    `,
  };

  const BLANK_LLM = {
    provider: "openai",
    model: "",
    base_url: "",
    vision_model: "",
    temperature: 0.3,
    max_tokens: 0,
    thinking: "",
    reasoning_effort: "",
    timeout_s: 60,
    max_retries: 2,
    proxy_enabled: false,
    proxy: "",
    cache: false,
    cache_ttl_s: 3600,
    billing_cache_hit: null,
    billing_cache_miss: null,
    billing_output: null,
    billing_offpeak_cache_hit: null,
    billing_offpeak_cache_miss: null,
    billing_offpeak_output: null,
    billing_peak_hours: "",
    billing_peak_days: "",
  };

  function llmDraft(item) {
    const draft = { ...BLANK_LLM };
    for (const key of Object.keys(BLANK_LLM)) {
      const value = item?.[key];
      if (value !== undefined && value !== null) draft[key] = value;
    }
    return draft;
  }

  function normalizeDowngrade(value) {
    const block = value || {};
    return {
      enabled: Boolean(block.enabled),
      model: block.model || "",
      max_turns: Number(block.max_turns || 0),
      window: block.window || "daily",
    };
  }

  const StProfilesView = {
    name: "StProfilesView",
    components: { StProfileField },
    setup() {
      const view = ref(null);
      const loading = ref(true);
      const error = ref("");
      const saving = ref(false);
      const testResults = reactive({});

      const modelModal = reactive({
        open: false,
        id: "",
        name: "",
        llm: { ...BLANK_LLM },
        apiKey: "",
        clearKey: false,
        note: "",
        noteType: "",
        busy: false,
        billingOpen: false,
      });

      const presetModal = reactive({
        open: false,
        id: "",
        name: "",
        builtin: false,
        roles: {},
        downgrade: normalizeDowngrade(null),
        note: "",
        noteType: "",
        busy: false,
      });

      async function load() {
        loading.value = true;
        try {
          const { data } = await S.request("/api/profiles");
          if (!data.ok) {
            error.value = data.message || "读取模型配置失败";
            return;
          }
          view.value = data;
          error.value = "";
          S.needGroupNames((data.bindings || []).map((item) => item.group));
        } catch (err) {
          error.value = String(err);
        } finally {
          loading.value = false;
        }
      }

      onMounted(load);

      // ---------------------------------------------------------------- 展示

      const models = computed(() => view.value?.models || []);
      const presets = computed(() => view.value?.role_presets || []);
      const bindings = computed(() => view.value?.bindings || []);
      const roleLabels = computed(() => view.value?.role_labels || []);
      // api_key 有自己的「留空不改 / 清除」语义，不走通用字段
      const fields = computed(() => (view.value?.fields || []).filter((item) => item.key !== "api_key"));

      function modelName(id) {
        if (!id) return "—";
        const hit = models.value.find((item) => item.id === id);
        return hit ? hit.name || hit.id : id;
      }

      function presetName(id) {
        if (!id) return "默认角色预设";
        const hit = presets.value.find((item) => item.id === id);
        return hit ? hit.name || hit.id : id;
      }

      function roleLabel(id) {
        const hit = roleLabels.value.find((item) => item.id === id);
        if (hit) return hit.label;
        return EXTRA_ROLE_LABELS[id] || id;
      }

      function roleModel(item, role) {
        const id = item?.roles?.[role] || "";
        if (id) return modelName(id);
        if (role === "join_prefilter") return "跟随对话模型";
        return item?.id === "default" || item?.builtin ? "未设置" : "继承默认角色预设";
      }

      function downgradeText(item) {
        const dg = item?.downgrade || {};
        if (!dg.enabled) return "未启用";
        return `超 ${dg.max_turns} 轮切 ${modelName(dg.model)}`;
      }

      const modelChoices = computed(() =>
        models.value.map((item) => ({ value: item.id, label: item.name || item.id })),
      );

      const presetIsBuiltin = computed(() => presetModal.builtin || presetModal.id === "default");

      const chatOptions = computed(() => {
        if (presetIsBuiltin.value) return modelChoices.value;
        return [{ value: "", label: "继承默认角色预设" }, ...modelChoices.value];
      });

      const joinOptions = computed(() => [
        { value: "", label: "继承默认角色预设 / 跟随对话模型" },
        ...modelChoices.value,
      ]);

      const downgradeOptions = computed(() => modelChoices.value);

      // ---------------------------------------------------------------- 保存

      async function saveProfiles(patch, successText) {
        if (saving.value) return false;
        saving.value = true;
        try {
          const { status, data } = await S.request("/api/profiles/save", {
            method: "POST",
            body: JSON.stringify(patch),
          });
          if (status === 401) return false;
          if (!data.ok) {
            const first = (data.issues || [])[0];
            S.toast(
              "模型配置没保存",
              "error",
              first ? `${first.path ? `${first.path}：` : ""}${first.message}` : data.message,
            );
            return false;
          }
          view.value = data.view;
          if (data.changed) S.toast(successText || "已保存", "success", data.backup ? "备份在 config.yaml.bak" : "");
          await S.bootstrap();
          return true;
        } catch (err) {
          S.toast("模型配置没保存", "error", String(err));
          return false;
        } finally {
          saving.value = false;
        }
      }

      // 提交整段模型时只带界面管得住的字段；手写的高级字段由后端按 id 合并保留
      function modelsPayload(extra) {
        const list = models.value.map((item) => ({
          id: item.id,
          name: item.name || item.id,
          llm: {
            provider: item.provider,
            model: item.model || "",
            base_url: item.base_url || "",
            vision_model: item.vision_model || "",
            temperature: Number(item.temperature ?? 0.3),
            max_tokens: Number(item.max_tokens ?? 0),
            thinking: item.thinking || "",
            reasoning_effort: item.reasoning_effort || "",
            timeout_s: Number(item.timeout_s ?? 60),
            max_retries: Number(item.max_retries ?? 2),
            proxy_enabled: Boolean(item.proxy_enabled),
            proxy: item.proxy || "",
            cache: Boolean(item.cache),
            cache_ttl_s: Number(item.cache_ttl_s ?? 3600),
            billing_cache_hit: item.billing_cache_hit ?? null,
            billing_cache_miss: item.billing_cache_miss ?? null,
            billing_output: item.billing_output ?? null,
            billing_offpeak_cache_hit: item.billing_offpeak_cache_hit ?? null,
            billing_offpeak_cache_miss: item.billing_offpeak_cache_miss ?? null,
            billing_offpeak_output: item.billing_offpeak_output ?? null,
            billing_peak_hours: item.billing_peak_hours ?? "",
            billing_peak_days: item.billing_peak_days ?? "",
          },
        }));
        // 编辑已有模型时按 id 替换原项；只有新建（无 id）才追加，交给后端分配 id
        if (extra) {
          const index = extra.id ? list.findIndex((item) => item.id === extra.id) : -1;
          if (index >= 0) list[index] = extra;
          else list.push(extra);
        }
        return list;
      }

      function presetsPayload(extra) {
        const list = presets.value.map((item) => ({
          id: item.id,
          name: item.name || item.id,
          roles: { ...(item.roles || {}) },
          downgrade: normalizeDowngrade(item.downgrade),
        }));
        if (extra) {
          const index = extra.id ? list.findIndex((item) => item.id === extra.id) : -1;
          if (index >= 0) list[index] = extra;
          else list.push(extra);
        }
        return list;
      }

      // ---------------------------------------------------------------- 模型

      const editingTitle = computed(() => (modelModal.id ? "编辑模型" : "新建模型"));

      function openNewModel() {
        modelModal.open = true;
        modelModal.id = "";
        modelModal.name = "";
        modelModal.llm = { ...BLANK_LLM };
        modelModal.apiKey = "";
        modelModal.clearKey = false;
        modelModal.note = "";
        modelModal.noteType = "";
        modelModal.billingOpen = false;
      }

      function openModel(item) {
        modelModal.open = true;
        modelModal.id = item.id;
        modelModal.name = item.name || item.id;
        modelModal.llm = llmDraft(item);
        modelModal.apiKey = "";
        modelModal.clearKey = false;
        modelModal.note = "";
        modelModal.noteType = "";
        modelModal.billingOpen = false;
      }

      const editingMask = computed(() => {
        if (!modelModal.id) return {};
        const hit = models.value.find((item) => item.id === modelModal.id);
        return hit?.api_key || {};
      });

      function draftLlm() {
        const llm = { ...modelModal.llm };
        if (modelModal.clearKey) llm.api_key = "";
        else if (modelModal.apiKey.trim()) llm.api_key = modelModal.apiKey.trim();
        return llm;
      }

      async function saveModel() {
        if (modelModal.busy) return;
        modelModal.busy = true;
        modelModal.note = "";
        try {
          const entry = {
            id: modelModal.id,
            name: modelModal.name.trim() || modelModal.id,
            llm: draftLlm(),
          };
          const ok = await saveProfiles(
            { models: modelsPayload(entry) },
            modelModal.id ? "模型已更新" : "模型已添加",
          );
          if (ok) {
            modelModal.open = false;
            await load();
            await S.bootstrap();
          }
        } finally {
          modelModal.busy = false;
        }
      }

      async function testDraft() {
        modelModal.busy = true;
        modelModal.note = "正在发起一次最小补全…";
        modelModal.noteType = "";
        try {
          const { status, data } = await S.request("/api/profiles/test", {
            method: "POST",
            body: JSON.stringify({ id: modelModal.id, llm: draftLlm() }),
          });
          if (status === 401) return;
          modelModal.note = probeDetail(data);
          modelModal.noteType = data.ok ? "ok" : "err";
        } catch (err) {
          modelModal.note = String(err);
          modelModal.noteType = "err";
        } finally {
          modelModal.busy = false;
        }
      }

      async function testSaved(item) {
        testResults[item.id] = "测试中…";
        try {
          const { data } = await S.request("/api/profiles/test", {
            method: "POST",
            body: JSON.stringify({ id: item.id }),
          });
          testResults[item.id] = probeDetail(data);
        } catch (err) {
          testResults[item.id] = String(err);
        }
      }

      async function removeModel(item) {
        if ((item.used_by || []).length) {
          const names = item.used_by.map((entry) => `${entry.name} · ${roleLabel(entry.role)}`).join("、");
          S.toast("这套模型还在被使用", "warning", `先从这些预设里换掉它：${names}`);
          return;
        }
        await saveProfiles({ models: modelsPayload().filter((entry) => entry.id !== item.id) }, `已删除 ${modelName(item.id)}`);
      }

      // ---------------------------------------------------------------- 角色配置预设

      function presetRolesOf(item) {
        const out = {};
        for (const role of roleLabels.value) out[role.id] = item?.roles?.[role.id] || "";
        if (!("chat" in out)) out.chat = "";
        if (!("join_prefilter" in out)) out.join_prefilter = "";
        return out;
      }

      function openNewPreset() {
        presetModal.open = true;
        presetModal.id = "";
        presetModal.name = "";
        presetModal.builtin = false;
        presetModal.roles = presetRolesOf(null);
        presetModal.downgrade = normalizeDowngrade(null);
        presetModal.note = "";
        presetModal.noteType = "";
      }

      function openPreset(item) {
        presetModal.open = true;
        presetModal.id = item.id;
        presetModal.name = item.name || item.id;
        presetModal.builtin = Boolean(item.builtin || item.id === "default");
        presetModal.roles = presetRolesOf(item);
        presetModal.downgrade = normalizeDowngrade(item.downgrade);
        presetModal.note = "";
        presetModal.noteType = "";
      }

      function copyPreset(item) {
        presetModal.open = true;
        presetModal.id = "";
        presetModal.name = `${item.name || item.id} 副本`;
        presetModal.builtin = false;
        presetModal.roles = presetRolesOf(item);
        presetModal.downgrade = normalizeDowngrade(item.downgrade);
        presetModal.note = "";
        presetModal.noteType = "";
      }

      function setDowngradeEnabled(value) {
        presetModal.downgrade.enabled = Boolean(value);
        if (presetModal.downgrade.enabled && Number(presetModal.downgrade.max_turns || 0) < 1) {
          presetModal.downgrade.max_turns = 1;
        }
      }

      async function savePreset() {
        if (presetModal.busy) return;
        if (presetIsBuiltin.value && !String(presetModal.roles.chat || "").trim()) {
          presetModal.note = "默认角色预设必须指定对话模型";
          presetModal.noteType = "err";
          return;
        }
        presetModal.busy = true;
        presetModal.note = "";
        try {
          const entry = {
            id: presetModal.id,
            name: presetModal.name.trim(),
            roles: { ...presetModal.roles },
            downgrade: normalizeDowngrade(presetModal.downgrade),
          };
          const ok = await saveProfiles(
            { role_presets: presetsPayload(entry) },
            presetModal.id ? "角色预设已更新" : "角色预设已添加",
          );
          if (ok) presetModal.open = false;
        } finally {
          presetModal.busy = false;
        }
      }

      async function removePreset(item) {
        if (!item || item.builtin || item.id === "default") return;
        const nextPresets = presetsPayload().filter((entry) => entry.id !== item.id);
        // 用到这套预设的群与单聊一并解绑：留着悬空引用只会让保存校验失败
        const nextBindings = bindings.value
          .filter((binding) => binding.preset !== item.id)
          .map((binding) => ({ group: binding.group, preset: binding.preset }));
        const nextDirects = (view.value?.direct_bindings || [])
          .filter((binding) => binding.preset !== item.id)
          .map((binding) => ({ user: binding.user, preset: binding.preset }));
        const patch = {
          role_presets: nextPresets,
          bindings: nextBindings,
          direct_bindings: nextDirects,
        };
        if (view.value?.group_default_preset === item.id) patch.group_default_preset = "";
        if (view.value?.direct_default_preset === item.id) patch.direct_default_preset = "";
        await saveProfiles(patch, `已删除角色预设 ${presetName(item.id)}`);
      }

      return {
        view, loading, error, saving, testResults,
        models, presets, bindings, roleLabels, fields,
        modelName, presetName, roleLabel, roleModel, downgradeText, providerLabel, fieldVisible,
        modelChoices, chatOptions, joinOptions, downgradeOptions, presetIsBuiltin,
        modelModal, presetModal, editingMask, editingTitle,
        openNewModel, openModel, saveModel, testDraft, testSaved, removeModel,
        openNewPreset, openPreset, copyPreset, savePreset, removePreset, setDowngradeEnabled,
        load, groupLabel: S.groupLabel,
      };
    },
    template: `
      <div class="stack view-scroll">
        <n-alert v-if="error" type="error" :bordered="false">{{ error }}</n-alert>

        <div class="stack" style="gap: 10px">
          <st-section-title title="模型列表">
            <n-button size="small" type="primary" @click="openNewModel">新建</n-button>
          </st-section-title>

          <div v-if="!models.length" class="empty-line">还没有模型。</div>
          <div v-else class="profile-cards">
            <n-card v-for="item in models" :key="item.id" size="small">
              <template #header>
                <div class="row">
                  <span style="font-weight: 620">{{ item.name || item.id }}</span>
                  <n-tag v-if="item.provider === 'gemini' && item.cache" size="tiny" type="info" :bordered="false">显式缓存</n-tag>
                </div>
              </template>
              <template #header-extra>
                <span class="muted mono" style="font-size: 11px">{{ item.id }}</span>
              </template>
              <div class="profile-grid">
                <div><span class="muted">模型</span><div class="mono">{{ item.model || '—' }}</div></div>
                <div><span class="muted">协议</span><div>{{ providerLabel(item.provider) }}</div></div>
                <div><span class="muted">端点</span><div class="mono truncate" :title="item.base_url">{{ item.base_url || '官方端点' }}</div></div>
                <div>
                  <span class="muted">密钥</span>
                  <div>
                    <n-tag v-if="item.api_key && item.api_key.set" size="tiny" :bordered="false">已设置 · {{ item.api_key.hint }}</n-tag>
                    <n-tag v-else size="tiny" type="warning" :bordered="false">未设置</n-tag>
                  </div>
                </div>
              </div>
              <div v-if="testResults[item.id]" class="probe-line mono">{{ testResults[item.id] }}</div>
              <template #action>
                <div class="row row-wrap">
                  <n-button size="small" quaternary :loading="testResults[item.id] === '测试中…'" @click="testSaved(item)">测试连接</n-button>
                  <n-button size="small" @click="openModel(item)">编辑</n-button>
                  <n-popconfirm @positive-click="removeModel(item)">
                    <template #trigger>
                      <n-button size="small" quaternary type="error" :disabled="(item.used_by || []).length > 0">删除</n-button>
                    </template>
                    删除这套模型？被角色预设引用时不可删除。
                  </n-popconfirm>
                </div>
              </template>
            </n-card>
          </div>
        </div>

        <div class="stack" style="gap: 10px; margin-top: 6px">
          <st-section-title title="角色配置预设">
            <n-button size="small" type="primary" @click="openNewPreset">新建</n-button>
          </st-section-title>

          <div v-if="!presets.length" class="empty-line">还没有角色预设。</div>
          <div v-else class="profile-cards">
            <n-card v-for="item in presets" :key="item.id" size="small">
              <template #header>
                <div class="row row-wrap">
                  <span style="font-weight: 620">{{ item.name || item.id }}</span>
                  <n-tag v-if="item.builtin || item.id === 'default'" size="tiny" :bordered="false">默认 · 不可删除</n-tag>
                  <n-tag v-if="(item.groups || []).length" size="tiny" :bordered="false">
                    {{ (item.groups || []).length }} 群
                  </n-tag>
                  <n-tag v-if="(item.directs || []).length" size="tiny" :bordered="false">
                    {{ (item.directs || []).length }} 单聊
                  </n-tag>
                </div>
              </template>
              <template #header-extra>
                <span class="muted mono" style="font-size: 11px">{{ item.id }}</span>
              </template>
              <div class="role-map-list">
                <div class="role-map-row">
                  <span class="muted">对话模型</span>
                  <span class="mono">{{ roleModel(item, 'chat') }}</span>
                </div>
                <div class="role-map-row">
                  <span class="muted">接话筛选模型 <span style="font-size: 11px">仅群聊</span></span>
                  <span class="mono">{{ roleModel(item, 'join_prefilter') }}</span>
                </div>
                <div class="role-map-row">
                  <span class="muted">超量降级</span>
                  <span class="mono">{{ downgradeText(item) }}</span>
                </div>
              </div>
              <template #action>
                <div class="row row-wrap">
                  <n-button size="small" @click="openPreset(item)">编辑</n-button>
                  <n-button size="small" quaternary @click="copyPreset(item)">复制</n-button>
                  <n-popconfirm v-if="!(item.builtin || item.id === 'default')" @positive-click="removePreset(item)">
                    <template #trigger>
                      <n-button size="small" quaternary type="error">删除</n-button>
                    </template>
                    删除这套角色预设？绑定它的群与单聊会回落到默认角色预设。
                  </n-popconfirm>
                </div>
              </template>
            </n-card>
          </div>
        </div>

        <n-modal
          v-model:show="modelModal.open"
          preset="card"
          :title="editingTitle"
          style="width: min(780px, 94vw)"
        >
          <n-form label-placement="top">
            <n-form-item label="名称">
              <n-input v-model:value="modelModal.name" placeholder="例如：主力模型 / 便宜模型" maxlength="40" />
            </n-form-item>
            <div class="field-grid">
              <st-profile-field
                v-for="field in fields.filter((item) => !item.key.startsWith('billing_') && fieldVisible(item, modelModal.llm))"
                :key="field.key"
                :field="field"
                :llm="modelModal.llm"
              />
            </div>
            <div class="advanced-block" style="margin-top: 8px; margin-bottom: 12px">
              <button
                class="advanced-toggle"
                type="button"
                :aria-expanded="String(modelModal.billingOpen)"
                @click="modelModal.billingOpen = !modelModal.billingOpen"
              >
                <span class="caret" :class="{ 'is-open': modelModal.billingOpen }">›</span>
                费用计价
              </button>
              <div v-show="modelModal.billingOpen" class="field-grid">
                <st-profile-field
                  v-for="field in fields.filter((item) => item.key.startsWith('billing_'))"
                  :key="field.key"
                  :field="field"
                  :llm="modelModal.llm"
                />
              </div>
            </div>
            <div class="stack" style="gap: 6px; margin-top: 4px">
              <div class="row">
                <n-input
                  v-model:value="modelModal.apiKey"
                  type="password"
                  show-password-on="click"
                  :placeholder="editingMask.set ? '留空表示不修改' : '必填'"
                  :disabled="modelModal.clearKey"
                  style="flex: 1"
                />
                <n-button
                  size="small"
                  tertiary
                  @click="modelModal.clearKey = !modelModal.clearKey; modelModal.apiKey = ''"
                >
                  {{ modelModal.clearKey ? '取消清除' : '清除' }}
                </n-button>
              </div>
              <n-tag v-if="modelModal.clearKey" size="tiny" type="warning" :bordered="false">保存后清空</n-tag>
              <n-tag v-else-if="editingMask.set" size="tiny" :bordered="false">已设置 · {{ editingMask.hint }}</n-tag>
              <n-tag v-else size="tiny" type="warning" :bordered="false">必填</n-tag>
            </div>
          </n-form>

          <div v-if="modelModal.note" class="probe-line" :class="modelModal.noteType" style="margin-top: 12px">{{ modelModal.note }}</div>

          <template #footer>
            <div class="row" style="justify-content: space-between">
              <n-button quaternary size="small" :loading="modelModal.busy" @click="testDraft">测试连接</n-button>
              <div class="row">
                <n-button size="small" @click="modelModal.open = false">取消</n-button>
                <n-button size="small" type="primary" :loading="modelModal.busy" @click="saveModel">保存</n-button>
              </div>
            </div>
          </template>
        </n-modal>

        <n-modal
          v-model:show="presetModal.open"
          preset="card"
          :title="presetModal.id ? '编辑角色预设' : '新建角色预设'"
          style="width: min(640px, 94vw)"
        >
          <n-form label-placement="top">
            <n-form-item label="名称">
              <n-input v-model:value="presetModal.name" placeholder="例如：主对话" maxlength="40" />
            </n-form-item>
            <n-form-item label="对话模型">
              <n-select
                :value="presetModal.roles.chat || ''"
                :options="chatOptions"
                @update:value="(value) => (presetModal.roles.chat = value)"
              />
            </n-form-item>
            <n-form-item label="接话筛选模型" feedback="仅群聊">
              <n-select
                :value="presetModal.roles.join_prefilter || ''"
                :options="joinOptions"
                @update:value="(value) => (presetModal.roles.join_prefilter = value)"
              />
            </n-form-item>
            <n-form-item label="超量降级">
              <n-switch :value="Boolean(presetModal.downgrade.enabled)" @update:value="setDowngradeEnabled" />
            </n-form-item>
            <template v-if="presetModal.downgrade.enabled">
              <n-form-item label="超量对话数量">
                <n-input-number
                  :value="presetModal.downgrade.max_turns"
                  :min="1"
                  :precision="0"
                  :show-button="false"
                  style="width: 100%"
                  @update:value="(value) => { if (value !== null) presetModal.downgrade.max_turns = value; }"
                />
              </n-form-item>
              <n-form-item label="超量降级模型">
                <n-select
                  :value="presetModal.downgrade.model || ''"
                  :options="downgradeOptions"
                  @update:value="(value) => (presetModal.downgrade.model = value)"
                />
              </n-form-item>
            </template>
          </n-form>

          <div v-if="presetModal.note" class="probe-line" :class="presetModal.noteType" style="margin-top: 12px">{{ presetModal.note }}</div>

          <template #footer>
            <div class="row" style="justify-content: flex-end">
              <n-button size="small" @click="presetModal.open = false">取消</n-button>
              <n-button size="small" type="primary" :loading="presetModal.busy" @click="savePreset">保存</n-button>
            </div>
          </template>
        </n-modal>
      </div>
    `,
  };

  S.views = S.views || {};
  S.views.profiles = StProfilesView;
})();
