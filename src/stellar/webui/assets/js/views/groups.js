/* ==========================================================================
   群配置：把群绑到「角色配置预设」上，而不是单个模型。
   模型与组合在「模型配置」页维护；这里只决定哪个群用哪套组合。
   没有绑定的群用「默认组合」；默认组合没设时，直接用「默认模型配置」对话。
   ========================================================================== */

(() => {
  "use strict";

  const { ref, computed, onMounted } = Vue;
  const S = window.Stellar;

  const StGroupsView = {
    name: "StGroupsView",
    setup() {
      const view = ref(null);
      const loading = ref(true);
      const error = ref("");
      const saving = ref(false);

      // 初值用 null：空串在 naive 里算「已选中一个空值」，占位提示不会显示
      const newGroup = ref(null);
      const newPreset = ref(null);
      const manualGroup = ref("");

      async function load() {
        loading.value = true;
        try {
          const { data } = await S.request("/api/profiles");
          if (!data.ok) {
            error.value = data.message || "读取群配置失败";
            return;
          }
          view.value = data;
          error.value = "";
          S.needGroupNames([
            ...(data.bindings || []).map((item) => item.group),
            ...(data.style_groups || []).map((item) => item.id),
          ]);
        } catch (err) {
          error.value = String(err);
        } finally {
          loading.value = false;
        }
      }

      onMounted(load);

      const presets = computed(() => view.value?.role_presets || []);
      const bindings = computed(() => view.value?.bindings || []);
      const activeId = computed(() => view.value?.active || "");

      function presetName(id) {
        if (!id) return "默认模型";
        const hit = presets.value.find((item) => item.id === id);
        return hit ? hit.name || hit.id : id;
      }

      const activeName = computed(() => presetName(activeId.value));

      // 空列表要说清是「没有记录过群」还是「记录过的都绑完了」
      const groupPlaceholder = computed(() => {
        if ((view.value?.style_groups || []).length) return "所有已记录的群都绑定过了";
        return "群风格还没有记录任何群";
      });

      const presetOptions = computed(() => [
        { value: "", label: "不指定：直接用默认模型" },
        ...presets.value.map((item) => ({ value: item.id, label: item.name || item.id })),
      ]);

      // 「群风格」记录过的群里还没绑定的那些：避免手填错 openid
      const freeGroups = computed(() => {
        const taken = new Set(bindings.value.map((item) => item.group));
        return (view.value?.style_groups || [])
          .filter((item) => !taken.has(item.id))
          .map((item) => ({
            value: item.id,
            label: [S.groupLabel(item.id), item.level_text, item.messages ? `${item.messages} 条` : ""]
              .filter(Boolean)
              .join(" · "),
          }));
      });

      async function save(patch, text) {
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
              "群配置没保存",
              "error",
              first ? `${first.path ? `${first.path}：` : ""}${first.message}` : data.message,
            );
            return false;
          }
          view.value = data.view;
          if (data.changed) S.toast(text || "已保存", "success", data.backup ? "备份在 config.yaml.bak" : "");
          await S.bootstrap();
          return true;
        } catch (err) {
          S.toast("群配置没保存", "error", String(err));
          return false;
        } finally {
          saving.value = false;
        }
      }

      function currentBindings() {
        return bindings.value.map((item) => ({ group: item.group, preset: item.preset || "" }));
      }

      async function setActive(value) {
        await save({ active: value }, `默认组合已改为 ${presetName(value)}`);
      }

      async function addBinding() {
        const group = newGroup.value;
        if (!group || !newPreset.value) return;
        const next = currentBindings();
        next.push({ group, preset: newPreset.value });
        const ok = await save({ bindings: next }, "已绑定");
        if (ok) {
          newGroup.value = null;
          newPreset.value = null;
        }
      }

      async function addManualBinding() {
        const group = manualGroup.value.trim();
        if (!group) return;
        if (!newPreset.value) {
          S.toast("先选一套组合", "warning");
          return;
        }
        if (bindings.value.some((item) => item.group === group)) {
          S.toast("这个群已经绑定了", "warning");
          return;
        }
        const next = currentBindings();
        next.push({ group, preset: newPreset.value });
        const ok = await save({ bindings: next }, "已绑定");
        if (ok) manualGroup.value = "";
      }

      async function removeBinding(binding) {
        await save({ bindings: currentBindings().filter((item) => item.group !== binding.group) }, "已解绑");
      }

      async function setBindingPreset(binding, presetId) {
        if (!presetId || presetId === binding.preset) return;
        const next = currentBindings();
        const target = next.find((item) => item.group === binding.group);
        if (!target) return;
        target.preset = presetId;
        await save({ bindings: next }, `这个群已改用 ${presetName(presetId)}`);
      }

      return {
        view, loading, error, saving,
        presets, bindings, activeId, activeName, presetOptions, freeGroups, groupPlaceholder,
        newGroup, newPreset, manualGroup,
        presetName,
        setActive, addBinding, addManualBinding, removeBinding, setBindingPreset,
        load, groupLabel: S.groupLabel,
      };
    },
    template: `
      <div class="stack">
        <div class="page-head">
          <div class="page-head-actions" style="margin-left: auto">
            <n-button quaternary size="small" :loading="loading" @click="load">刷新</n-button>
          </div>
        </div>

        <n-alert v-if="error" type="error" :bordered="false">{{ error }}</n-alert>

        <n-card size="small" title="默认组合">
          <template #header-extra>
            <n-tag size="tiny" :bordered="false">未绑定群 · 后台调用</n-tag>
          </template>
          <div class="row" style="gap: 10px; align-items: flex-end">
            <div style="min-width: 280px; flex: 1; max-width: 420px">
              <n-select
                :value="activeId"
                :options="presetOptions"
                size="small"
                :loading="saving"
                @update:value="setActive"
              />
            </div>
            <span class="muted" style="font-size: 12px">当前：{{ activeName }}</span>
          </div>
        </n-card>

        <div v-if="!presets.length" class="empty-line">
          还没有角色组合。先去「模型配置」页建一套，再回来给群绑定。
        </div>

        <div v-if="!bindings.length" class="empty-line">还没有群绑定。下面的「绑定一个群」可以加。</div>
        <div v-else class="profile-cards">
          <n-card v-for="binding in bindings" :key="binding.group" size="small" class="binding-card">
            <template #header>
              <div>
                <div style="font-weight: 620">{{ groupLabel(binding.group) }}</div>
                <div class="muted mono" style="font-size: 11px">{{ binding.group }}</div>
              </div>
            </template>
            <template #header-extra>
              <n-popconfirm @positive-click="removeBinding(binding)">
                <template #trigger><n-button size="tiny" quaternary type="error">解绑</n-button></template>
                解绑这个群？它会改回用默认组合（没设就是默认模型）。
              </n-popconfirm>
            </template>

            <n-select
              :value="binding.preset"
              :options="presetOptions"
              size="small"
              @update:value="(value) => setBindingPreset(binding, value)"
            />
          </n-card>
        </div>

        <n-card v-if="presets.length" size="small" title="绑定一个群">
          <div class="row row-wrap" style="align-items: flex-end; gap: 10px">
            <div style="flex: 1; min-width: 220px; max-width: 320px">
              <div class="muted" style="font-size: 11.5px; margin-bottom: 4px">群</div>
              <n-select
                v-if="freeGroups.length"
                v-model:value="newGroup"
                :options="freeGroups"
                placeholder="选择群"
                filterable
                size="small"
              />
              <div v-else class="muted" style="font-size: 12px; padding: 5px 0">{{ groupPlaceholder }}</div>
            </div>
            <div style="width: 200px; flex: none">
              <div class="muted" style="font-size: 11.5px; margin-bottom: 4px">角色组合</div>
              <n-select
                v-model:value="newPreset"
                :options="presets.map((item) => ({ value: item.id, label: item.name || item.id }))"
                size="small"
              />
            </div>
            <n-button type="primary" size="small" :disabled="!newGroup || !newPreset" :loading="saving" @click="addBinding">添加</n-button>
          </div>
          <div class="row" style="margin-top: 10px; gap: 8px">
            <n-input v-model:value="manualGroup" size="small" placeholder="或手填群 openid" style="max-width: 300px" />
            <n-button size="small" :disabled="!manualGroup.trim() || !newPreset" @click="addManualBinding">按 openid 绑定</n-button>
          </div>
        </n-card>
      </div>
    `,
  };

  S.views = S.views || {};
  S.views.groups = StGroupsView;
})();
