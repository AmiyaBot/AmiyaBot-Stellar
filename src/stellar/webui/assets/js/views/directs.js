/* ==========================================================================
   单聊管理：左侧单聊用户列表、右侧当前用户。
   用户能配四件事：聊天记录、会话记忆、按用户覆盖的私聊配置、角色预设绑定；
   「所有单聊 · 默认」放 direct 段的全局策略与单聊默认角色预设。
   ========================================================================== */

(() => {
  "use strict";

  const { ref, computed, watch, onMounted, onBeforeUnmount, nextTick } = Vue;
  const S = window.Stellar;
  const { cloneValue, GmField } = window.StellarGroupField;

  const ACCESS_OPTIONS = [
    { value: "default", label: "默认" },
    { value: "allow", label: "白名单" },
    { value: "block", label: "屏蔽" },
  ];

  // 聊天记录一页多少条：够铺两三屏，翻页时一次补一屏
  const CHAT_PAGE = 60;
  // 距离顶部多少像素就开始补更早的消息
  const CHAT_PRELOAD_PX = 56;
  // 窗口自动刷新间隔：有人正在打字时，隔几秒进来一条比整页刷新自然
  const CHAT_POLL_MS = 5000;
  // QQ 图床的图：有防盗链、原生链接多是 http，统一走控制台同源代理
  const QQ_IMAGE_HOSTS = ["qpic.cn", "qq.com", "qq.com.cn", "gtimg.cn"];
  const DIRECT_DEFAULT_KEYS = ["enabled", "access_mode", "record_chat"];

  const StDirectsView = {
    name: "StDirectsView",
    components: { GmField },
    setup() {
      const view = ref(null);
      const profiles = ref(null);
      const detail = ref(null);
      const loading = ref(true);
      const detailLoading = ref(false);
      const saving = ref(false);
      const error = ref("");
      const query = ref("");
      const accountId = ref("");
      const selected = ref("");
      const manualOpenid = ref("");
      // 手填 openid 打开的用户：本地先占一个位置，发过消息后才会出现在后端列表里
      const extraUsers = ref([]);
      // 全局默认草稿（direct 段三项 + 单聊默认角色预设）
      const globalDraft = ref({});
      const defaultPresetDraft = ref("");
      // 本用户的按段覆盖草稿（{ section: { field: value } }）；空表 = 全部继承
      const sectionDrafts = ref({});
      const activeSection = ref("");
      const advancedOpen = ref(false);
      const activeTab = ref("chat");
      // 备注名编辑与访问档位
      const aliasDraft = ref("");
      // 会话记忆
      const session = ref(null);
      // 聊天记录
      const chatMessages = ref([]);
      const chatTotal = ref(0);
      const chatHasMore = ref(false);
      const chatEnabled = ref(true);
      const chatLoading = ref(false);
      const chatOlder = ref(false);
      const chatError = ref("");
      const chatScroller = ref(null);
      let chatStick = true;
      let chatTimer = 0;
      // 机器人消息对应的回复记录：抽屉里复用「回复记录」页的详情组件
      const recordOpen = ref(false);
      const recordId = ref("");
      const record = ref(null);
      const recordLoading = ref(false);

      const accounts = computed(() => view.value?.accounts || []);
      const accountOptions = computed(() =>
        accounts.value.map((item) => ({
          value: item.id,
          label: item.name && item.name !== item.id ? `${item.name}（${item.id}）` : item.id,
        })),
      );
      const users = computed(() => view.value?.users || []);
      const allUsers = computed(() => {
        const ids = new Set(users.value.map((item) => item.id));
        const missing = extraUsers.value.filter((item) => !ids.has(item.id));
        return [...users.value, ...missing];
      });
      const presets = computed(() => view.value?.presets || []);
      const defaultPresetOptions = computed(() => [
        { value: "", label: "默认角色预设" },
        ...presets.value.map((item) => ({ value: item.id, label: item.name || item.id })),
      ]);
      const bindingOptions = computed(() => [
        { value: "", label: "继承单聊默认" },
        ...presets.value.map((item) => ({ value: item.id, label: item.name || item.id })),
      ]);
      const directFields = computed(() => view.value?.direct?.fields || []);
      const isDefault = computed(() => selected.value === "");
      const editable = computed(() => Boolean(view.value?.editable));

      function userLabel(item) {
        if (!item) return "";
        return item.alias || item.nickname || shortId(item.id);
      }

      const filtered = computed(() => {
        const needle = query.value.trim().toLowerCase();
        if (!needle) return allUsers.value;
        return allUsers.value.filter((item) => {
          const hay = [item.alias, item.nickname, item.id, item.display_name]
            .map((part) => String(part || "").toLowerCase())
            .join(" ");
          return hay.includes(needle);
        });
      });

      const selectedMeta = computed(() => detail.value?.meta || {});
      const selectedName = computed(
        () =>
          selectedMeta.value.alias ||
          selectedMeta.value.nickname ||
          shortId(selected.value),
      );
      const accessValue = computed(() => selectedMeta.value.access || "default");
      const aliasDirty = computed(
        () => aliasDraft.value.trim() !== String(selectedMeta.value.alias || "").trim(),
      );

      const dirtyCount = computed(() => {
        if (!isDefault.value) return 0;
        const base = view.value?.direct?.values || {};
        let count = 0;
        for (const key of DIRECT_DEFAULT_KEYS) {
          if (JSON.stringify(globalDraft.value[key] ?? null) !== JSON.stringify(base[key] ?? null)) count += 1;
        }
        if ((defaultPresetDraft.value || "") !== (view.value?.direct_default_preset || "")) count += 1;
        return count;
      });

      // 「所有单聊 · 默认」页的生效预设摘要：对话模型 + 降级规则
      const effectiveDefaultSummary = computed(() => {
        const pv = profiles.value;
        const presetsList = (pv && pv.role_presets) || [];
        const modelsList = (pv && pv.models) || [];
        if (!presetsList.length) return null;
        const configured = view.value?.direct_default_preset || "";
        const fallbackId = view.value?.default_preset_id || "default";
        const found =
          presetsList.find((item) => item.id === configured) ||
          presetsList.find((item) => item.id === fallbackId) ||
          presetsList[0];
        if (!found) return null;
        const basePreset = presetsList.find((item) => item.id === fallbackId) || found;
        const modelName = (id) => {
          if (!id) return "";
          const hit = modelsList.find((item) => item.id === id);
          return hit ? hit.name || hit.id : id;
        };
        const chatId = (found.roles && found.roles.chat) || (basePreset.roles && basePreset.roles.chat) || "";
        const dg = found.downgrade || basePreset.downgrade || {};
        const active = Boolean(dg.enabled && dg.model && Number(dg.max_turns) > 0);
        return {
          presetName: found.name || found.id,
          chatModel: modelName(chatId) || "—",
          downgradeText: active ? `满 ${dg.max_turns} 轮/天 → ${modelName(dg.model)}` : "未启用",
        };
      });

      const directSections = computed(() => detail.value?.direct_sections || view.value?.sections || []);
      const currentSection = computed(
        () => directSections.value.find((sec) => sec.id === activeSection.value) || directSections.value[0],
      );
      const sectionOptions = computed(() =>
        directSections.value.map((sec) => {
          const cnt = Object.keys(sectionDrafts.value[sec.id] || {}).length;
          return { value: sec.id, label: cnt ? `${sec.title} (${cnt})` : sec.title };
        }),
      );
      const coreFields = computed(() => {
        const sec = currentSection.value;
        return (sec?.fields || []).filter((field) => !field.advanced);
      });
      const advancedFields = computed(() => {
        const sec = currentSection.value;
        return (sec?.fields || []).filter((field) => Boolean(field.advanced));
      });
      const totalOverrideCount = computed(() =>
        Object.values(sectionDrafts.value).reduce((sum, sec) => sum + Object.keys(sec || {}).length, 0),
      );
      const userDirtyCount = computed(() => {
        if (isDefault.value) return 0;
        const baseSecs = detail.value?.section_overrides || {};
        const currSecs = sectionDrafts.value || {};
        const secNames = new Set([...Object.keys(baseSecs), ...Object.keys(currSecs)]);
        let count = 0;
        for (const sec of secNames) {
          const base = baseSecs[sec] || {};
          const curr = currSecs[sec] || {};
          const keys = new Set([...Object.keys(base), ...Object.keys(curr)]);
          for (const key of keys) {
            const hasBase = Object.prototype.hasOwnProperty.call(base, key);
            const hasCurr = Object.prototype.hasOwnProperty.call(curr, key);
            if (hasBase !== hasCurr || JSON.stringify(base[key]) !== JSON.stringify(curr[key])) count += 1;
          }
        }
        return count;
      });

      const quota = computed(() => detail.value?.quota || {});
      const quotaStatus = computed(() => {
        const q = quota.value;
        if (q.downgraded) {
          const label = q.model_name || q.model || "降级模型";
          return { label: `已降级 → ${label}`, type: "warning" };
        }
        if (q.enabled) return { label: "主力模型", type: "success" };
        return { label: "未启用降级", type: "default" };
      });

      const sessionTurns = computed(() => {
        const turns = session.value?.turns || [];
        return turns.map((turn, index) => ({
          index,
          content: turn.content || "",
          label: turn.role === "user" ? "用户" : "回复",
          type: turn.role === "user" ? "info" : "success",
        }));
      });
      const sessionTurnCount = computed(() => session.value?.turn_count || 0);

      // ---------------------------------------------------------- 账户与列表

      function shortId(id) {
        const text = String(id || "");
        return text.length > 14 ? `${text.slice(0, 6)}…${text.slice(-4)}` : text;
      }

      function initialOf(name) {
        return String(name || "?").slice(0, 1).toUpperCase() || "?";
      }

      function accountQuery() {
        return accountId.value ? `&account=${encodeURIComponent(accountId.value)}` : "";
      }

      async function load() {
        loading.value = true;
        try {
          const path = accountId.value ? `/api/directs?account=${encodeURIComponent(accountId.value)}` : "/api/directs";
          const { data } = await S.request(path);
          if (!data.ok) {
            error.value = data.message || "读取单聊配置失败";
            return;
          }
          view.value = data;
          if (!accountId.value || !(data.accounts || []).some((item) => item.id === accountId.value)) {
            accountId.value = data.account || (data.accounts || [])[0]?.id || "";
          }
          S.store.activeAccount = accountId.value;
          globalDraft.value = { ...(data.direct?.values || {}) };
          defaultPresetDraft.value = data.direct_default_preset || "";
          error.value = "";
        } catch (err) {
          error.value = String(err);
        } finally {
          loading.value = false;
        }
      }

      async function loadProfiles() {
        try {
          const { data } = await S.request("/api/profiles");
          if (data.ok) profiles.value = data;
        } catch (err) {
          // 摘要读不到就不显示，不打断主页面
        }
      }

      async function loadDetail(user) {
        if (!user) return;
        detailLoading.value = true;
        detail.value = null;
        try {
          const q = new URLSearchParams({ user });
          if (accountId.value) q.set("account", accountId.value);
          const { data } = await S.request(`/api/directs/detail?${q.toString()}`);
          if (selected.value !== user) return;
          if (!data.ok) {
            error.value = data.message || "读取这个单聊的配置失败";
            return;
          }
          detail.value = data;
          sectionDrafts.value = cloneValue(data.section_overrides || {});
          aliasDraft.value = data.meta?.alias || "";
          session.value = data.session || null;
          const ids = (data.direct_sections || []).map((sec) => sec.id);
          if (ids.length && !ids.includes(activeSection.value)) activeSection.value = ids[0];
          error.value = "";
        } catch (err) {
          if (selected.value === user) error.value = String(err);
        } finally {
          if (selected.value === user) detailLoading.value = false;
        }
      }

      function selectAccount(id) {
        const next = String(id || "");
        if (!next || next === accountId.value) return;
        accountId.value = next;
        S.store.activeAccount = next;
        selected.value = "";
        detail.value = null;
        sectionDrafts.value = {};
        extraUsers.value = [];
        activeTab.value = "chat";
        load();
      }

      function selectUser(id) {
        selected.value = String(id || "");
      }

      function openManual() {
        const id = manualOpenid.value.trim();
        if (!id) return;
        if (!allUsers.value.some((item) => item.id === id)) {
          extraUsers.value = [
            ...extraUsers.value,
            {
              id,
              alias: "",
              nickname: "",
              display_name: id,
              access: "default",
              account: accountId.value,
              messages: 0,
              preset: "",
              preset_name: "",
              override_count: 0,
              turn_count: 0,
              quota: {},
            },
          ];
        }
        selected.value = id;
        manualOpenid.value = "";
      }

      async function refresh() {
        await load();
        if (selected.value) {
          await loadDetail(selected.value);
          if (activeTab.value === "chat") await loadChat();
          if (activeTab.value === "session") await loadSession();
        }
      }

      // ---------------------------------------------------------- 聊天记录

      function chatPath(extra = {}) {
        const q = new URLSearchParams({ user: selected.value, limit: String(CHAT_PAGE), ...extra });
        if (accountId.value) q.set("account", accountId.value);
        return `/api/directs/chat?${q.toString()}`;
      }

      async function loadChat() {
        const user = selected.value;
        if (!user || chatLoading.value) return;
        chatLoading.value = true;
        try {
          const { data } = await S.request(chatPath());
          if (selected.value !== user) return;
          if (!data.ok) {
            chatError.value = data.message || "读取聊天记录失败";
            return;
          }
          chatEnabled.value = data.enabled !== false;
          chatMessages.value = data.messages || [];
          chatTotal.value = data.total || 0;
          chatHasMore.value = Boolean(data.has_more);
          chatError.value = "";
          scrollChatToBottom();
        } catch (err) {
          if (selected.value === user) chatError.value = String(err);
        } finally {
          chatLoading.value = false;
          if (selected.value && selected.value !== user && activeTab.value === "chat" && !chatMessages.value.length) {
            loadChat();
          }
        }
      }

      // QQ 的表情在正文里是 <faceType=…> 这类标记，聊天窗口不该把它当字显示
      function chatText(text) {
        const raw = String(text || "");
        const cleaned = raw
          .replace(/<faceType=[^>]*>/g, "")
          .replace(/<qqbot-at-user[^>]*>/g, "")
          .replace(/<@!?[^>\s]+>/g, "")
          .trim();
        if (!cleaned && raw.trim()) return "〔表情〕";
        return cleaned;
      }

      async function loadOlderChat() {
        const user = selected.value;
        const first = chatMessages.value[0];
        if (!user || !first || !chatHasMore.value || chatOlder.value) return;
        chatOlder.value = true;
        const box = chatScroller.value;
        const height = box ? box.scrollHeight : 0;
        try {
          const { data } = await S.request(chatPath({ before: String(first.seq) }));
          if (selected.value !== user || !data.ok) return;
          chatMessages.value = [...(data.messages || []), ...chatMessages.value];
          chatHasMore.value = Boolean(data.has_more);
          chatTotal.value = data.total ?? chatTotal.value;
          await nextTick();
          if (box) box.scrollTop = box.scrollHeight - height;
        } catch (err) {
          S.toast("更早的消息没读到", "error", String(err));
        } finally {
          chatOlder.value = false;
        }
      }

      function onChatScroll() {
        const box = chatScroller.value;
        if (!box) return;
        chatStick = box.scrollHeight - box.scrollTop - box.clientHeight < 32;
        if (chatOlder.value || !chatHasMore.value) return;
        if (box.scrollTop <= CHAT_PRELOAD_PX) loadOlderChat();
      }

      function chatAtBottom() {
        const box = chatScroller.value;
        if (!box) return true;
        return box.scrollHeight - box.scrollTop - box.clientHeight < 32;
      }

      function stickChat() {
        if (!chatStick) return;
        nextTick(() => {
          const box = chatScroller.value;
          if (box) box.scrollTop = box.scrollHeight;
        });
      }

      function onChatImageLoad() {
        if (chatStick) stickChat();
      }

      function scrollChatToBottom() {
        chatStick = true;
        stickChat();
        window.setTimeout(stickChat, 400);
        window.setTimeout(stickChat, 1200);
      }

      async function pollChat() {
        if (activeTab.value !== "chat" || !selected.value || chatLoading.value) return;
        const last = chatMessages.value[chatMessages.value.length - 1];
        if (!last) {
          loadChat();
          return;
        }
        const user = selected.value;
        try {
          const { data } = await S.request(chatPath({ after: String(last.seq) }));
          if (selected.value !== user || !data.ok || !(data.messages || []).length) return;
          if (activeTab.value !== "chat") return;
          const stick = chatAtBottom();
          chatMessages.value = [...chatMessages.value, ...data.messages];
          chatTotal.value = data.total ?? chatTotal.value;
          if (stick) stickChat();
        } catch (err) {
          // 自动刷新失败不打扰：下一轮还会试
        }
      }

      function startPolling() {
        stopPolling();
        chatTimer = window.setInterval(pollChat, CHAT_POLL_MS);
      }

      function stopPolling() {
        if (chatTimer) window.clearInterval(chatTimer);
        chatTimer = 0;
      }

      function connectable(msg) {
        return Boolean(msg && msg.role === "bot" && msg.record);
      }

      function bubbleClickable(msg) {
        return connectable(msg);
      }

      function bubbleTitle(msg) {
        return connectable(msg) ? "查看这条回复的记录" : "";
      }

      function openBubble(msg) {
        if (!connectable(msg)) return;
        openRecord(msg);
      }

      async function openRecord(msg) {
        const id = msg && msg.record;
        if (!id || recordLoading.value) return;
        recordId.value = id;
        record.value = null;
        recordOpen.value = true;
        recordLoading.value = true;
        try {
          const { status, data } = await S.request(`/api/records/${encodeURIComponent(id)}`);
          if (recordId.value !== id) return;
          if (status === 404) {
            S.toast("这条回复记录不在了", "warning", data.message || "");
            return;
          }
          if (!data.ok) {
            S.toast("回复记录没读到", "error", data.message || `HTTP ${status}`);
            return;
          }
          record.value = data.record || null;
        } catch (err) {
          if (recordId.value === id) S.toast("回复记录没读到", "error", String(err));
        } finally {
          if (recordId.value === id) recordLoading.value = false;
        }
      }

      async function clearChat() {
        if (!selected.value) return;
        const target = selected.value;
        try {
          const { status, data } = await S.request("/api/directs/chat/clear", {
            method: "POST",
            body: JSON.stringify({ user: target }),
          });
          if (status === 401) return;
          if (!data.ok) return S.toast("没清掉", "error", data.message || `HTTP ${status}`);
          if (selected.value === target) {
            chatMessages.value = [];
            chatTotal.value = 0;
            chatHasMore.value = false;
          }
          const item = allUsers.value.find((entry) => entry.id === target);
          if (item) item.messages = 0;
          S.toast("已清空聊天记录", "success");
        } catch (err) {
          S.toast("没清掉", "error", String(err));
        }
      }

      function chatClock(ts) {
        if (!ts) return "";
        return new Date(ts * 1000).toLocaleTimeString("zh-CN", { hour12: false, hour: "2-digit", minute: "2-digit" });
      }

      function chatDayKey(ts) {
        const date = new Date(ts * 1000);
        return `${date.getFullYear()}-${date.getMonth() + 1}-${date.getDate()}`;
      }

      function chatDay(ts) {
        const date = new Date(ts * 1000);
        const today = new Date();
        const sameDay = (a, b) =>
          a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
        if (sameDay(date, today)) return "今天";
        if (sameDay(date, new Date(today.getTime() - 86400000))) return "昨天";
        return date.toLocaleDateString("zh-CN", { month: "long", day: "numeric" });
      }

      function showChatDay(index) {
        if (!index) return true;
        const prev = chatMessages.value[index - 1];
        const current = chatMessages.value[index];
        return !prev || chatDayKey(prev.ts) !== chatDayKey(current.ts);
      }

      function chatImage(url) {
        const text = String(url || "");
        if (!/^https?:\/\//i.test(text)) return "";
        let host = "";
        try {
          host = new URL(text).hostname.toLowerCase();
        } catch (error) {
          return "";
        }
        const isQq = QQ_IMAGE_HOSTS.some((suffix) => host === suffix || host.endsWith("." + suffix));
        if (!isQq) return text;
        const token = S.store.token || "";
        const q = `url=${encodeURIComponent(text)}${token ? `&token=${encodeURIComponent(token)}` : ""}`;
        return `/api/groups/chat/image?${q}`;
      }

      function chatAvatar(msg) {
        const name = String(msg.name || "");
        return name.slice(0, 1).toUpperCase() || (msg.role === "bot" ? "机" : "?");
      }

      // ---------------------------------------------------------- 会话记忆

      async function loadSession() {
        const user = selected.value;
        if (!user) return;
        try {
          const { data } = await S.request(`/api/directs/session?user=${encodeURIComponent(user)}`);
          if (selected.value !== user) return;
          if (!data.ok) return;
          session.value = data.session || null;
        } catch (err) {
          if (selected.value === user) S.toast("会话记忆没读到", "error", String(err));
        }
      }

      async function resetSession() {
        if (!selected.value) return;
        const target = selected.value;
        try {
          const { status, data } = await S.request("/api/directs/session/reset", {
            method: "POST",
            body: JSON.stringify({ user: target }),
          });
          if (status === 401) return;
          if (!data.ok) return S.toast("没清掉", "error", data.message || `HTTP ${status}`);
          if (selected.value === target) {
            session.value = data.session || null;
            if (detail.value) detail.value.session = session.value;
          }
          const item = allUsers.value.find((entry) => entry.id === target);
          if (item) item.turn_count = 0;
          S.toast("已清空会话记忆", "success");
        } catch (err) {
          S.toast("没清掉", "error", String(err));
        }
      }

      function fmtTtl(seconds) {
        const value = Number(seconds) || 0;
        if (value <= 0) return "—";
        if (value < 60) return `${Math.round(value)} 秒`;
        const minutes = Math.floor(value / 60);
        if (minutes < 60) return `${minutes} 分 ${Math.round(value % 60)} 秒`;
        const hours = Math.floor(minutes / 60);
        if (hours < 24) return `${hours} 小时 ${minutes % 60} 分`;
        return `${Math.floor(hours / 24)} 天 ${hours % 24} 小时`;
      }

      // ---------------------------------------------------------- 全局默认

      function defaultFieldValue(field) {
        return globalDraft.value[field.key];
      }

      function setDefaultField(field, value) {
        globalDraft.value = { ...globalDraft.value, [field.key]: value };
      }

      function resetDefaults() {
        globalDraft.value = { ...(view.value?.direct?.values || {}) };
        defaultPresetDraft.value = view.value?.direct_default_preset || "";
        S.toast("已恢复成文件里的值", "info");
      }

      async function saveDefaults() {
        if (saving.value) return;
        if (!dirtyCount.value) return S.toast("没有改动", "info");
        const base = view.value?.direct?.values || {};
        const values = {};
        for (const key of DIRECT_DEFAULT_KEYS) {
          if (JSON.stringify(globalDraft.value[key] ?? null) !== JSON.stringify(base[key] ?? null)) {
            values[`direct.${key}`] = globalDraft.value[key];
          }
        }
        const presetChanged =
          (defaultPresetDraft.value || "") !== (view.value?.direct_default_preset || "");
        saving.value = true;
        try {
          if (Object.keys(values).length) {
            const { status, data } = await S.request("/api/save", {
              method: "POST",
              body: JSON.stringify({ values, servers: undefined, force: false }),
            });
            if (status === 401) return;
            if (status === 422) {
              const first = (data.issues || [])[0];
              return S.toast(
                "默认值没保存",
                "error",
                first ? `${first.path}：${first.message}` : data.message,
              );
            }
            if (!data.ok) return S.toast("默认值没保存", "error", data.message || `HTTP ${status}`);
          }
          if (presetChanged) {
            const { status, data } = await S.request("/api/profiles/save", {
              method: "POST",
              body: JSON.stringify({ direct_default_preset: defaultPresetDraft.value || "" }),
            });
            if (status === 401) return;
            if (!data.ok) {
              const first = (data.issues || [])[0];
              return S.toast(
                "默认角色预设没保存",
                "error",
                first ? `${first.path}：${first.message}` : data.message,
              );
            }
          }
          await S.bootstrap();
          await load();
          S.toast("已保存单聊默认", "success", "没单独设置的私聊按这个生效");
        } catch (err) {
          S.toast("默认值没保存", "error", String(err));
        } finally {
          saving.value = false;
        }
      }

      // ---------------------------------------------------------- 单聊配置

      function valueOf(field, sectionId = currentSection.value?.id || "") {
        const secDraft = sectionDrafts.value[sectionId] || {};
        if (Object.prototype.hasOwnProperty.call(secDraft, field.key)) return secDraft[field.key];
        const eff = detail.value?.effective_sections?.[sectionId];
        if (eff && Object.prototype.hasOwnProperty.call(eff, field.key)) return eff[field.key];
        return detail.value?.global_sections?.[sectionId]?.[field.key];
      }

      function isOverridden(field, sectionId = currentSection.value?.id || "") {
        return Object.prototype.hasOwnProperty.call(sectionDrafts.value[sectionId] || {}, field.key);
      }

      function toggleField(field, sectionId = currentSection.value?.id || "") {
        if (isDefault.value || !editable.value) return;
        const next = cloneValue(sectionDrafts.value || {});
        const sec = { ...(next[sectionId] || {}) };
        if (Object.prototype.hasOwnProperty.call(sec, field.key)) {
          delete sec[field.key];
          if (Object.keys(sec).length) next[sectionId] = sec;
          else delete next[sectionId];
          sectionDrafts.value = next;
          return;
        }
        const fallback =
          detail.value?.effective_sections?.[sectionId]?.[field.key] ??
          detail.value?.global_sections?.[sectionId]?.[field.key] ??
          null;
        sec[field.key] = cloneValue(fallback);
        next[sectionId] = sec;
        sectionDrafts.value = next;
      }

      function setField(field, value, sectionId = currentSection.value?.id || "") {
        if (isDefault.value || !isOverridden(field, sectionId)) return;
        const next = cloneValue(sectionDrafts.value || {});
        next[sectionId] = { ...(next[sectionId] || {}), [field.key]: value };
        sectionDrafts.value = next;
      }

      async function saveConfig() {
        if (saving.value || !selected.value) return;
        const baseSecs = detail.value?.section_overrides || {};
        const currSecs = sectionDrafts.value || {};
        const secNames = new Set([...Object.keys(baseSecs), ...Object.keys(currSecs)]);
        const setPayload = {};
        const deletePayload = {};
        for (const sec of secNames) {
          const base = baseSecs[sec] || {};
          const curr = currSecs[sec] || {};
          const keys = new Set([...Object.keys(base), ...Object.keys(curr)]);
          for (const key of keys) {
            const hasBase = Object.prototype.hasOwnProperty.call(base, key);
            const hasCurr = Object.prototype.hasOwnProperty.call(curr, key);
            if (!hasCurr && hasBase) {
              (deletePayload[sec] = deletePayload[sec] || []).push(key);
            } else if (hasCurr && (!hasBase || JSON.stringify(base[key]) !== JSON.stringify(curr[key]))) {
              (setPayload[sec] = setPayload[sec] || {})[key] = curr[key];
            }
          }
        }
        saving.value = true;
        try {
          const { status, data } = await S.request("/api/directs/config", {
            method: "POST",
            body: JSON.stringify({
              user: selected.value,
              account: accountId.value,
              version: detail.value?.version ?? null,
              set: setPayload,
              delete: deletePayload,
            }),
          });
          if (status === 401) return;
          if (status === 409) {
            S.toast("配置已被其他来源更新", "warning", "已刷新最新配置，请检查后再保存");
            await loadDetail(selected.value);
            return;
          }
          if (!data.ok) return S.toast("单聊配置没保存", "error", data.message || `HTTP ${status}`);
          view.value = data.view || view.value;
          await loadDetail(selected.value);
          const count = totalOverrideCount.value;
          S.toast(count ? "已保存这个单聊的配置" : "已恢复全部继承", "success", `${count} 项覆盖 · 立即生效`);
        } catch (err) {
          S.toast("单聊配置没保存", "error", String(err));
        } finally {
          saving.value = false;
        }
      }

      async function resetConfig() {
        if (!selected.value) return;
        sectionDrafts.value = {};
        await saveConfig();
      }

      async function setPreset(value) {
        if (saving.value || isDefault.value || !selected.value) return;
        const source = view.value?.direct_bindings || [];
        const next = source
          .filter((item) => item.user !== selected.value)
          .map((item) => ({ user: item.user, preset: item.preset || "" }));
        if (value) next.push({ user: selected.value, preset: value });
        saving.value = true;
        try {
          const { status, data } = await S.request("/api/profiles/save", {
            method: "POST",
            body: JSON.stringify({ direct_bindings: next }),
          });
          if (status === 401) return;
          if (!data.ok) {
            const first = (data.issues || [])[0];
            return S.toast(
              "角色预设没保存",
              "error",
              first ? `${first.path}：${first.message}` : data.message,
            );
          }
          await refresh();
          await S.bootstrap();
          S.toast("已更新这个单聊的角色预设", "success", data.backup ? "备份在 config.yaml.bak" : "");
        } catch (err) {
          S.toast("角色预设没保存", "error", String(err));
        } finally {
          saving.value = false;
        }
      }

      async function resetQuota() {
        if (!selected.value || saving.value) return;
        const target = selected.value;
        saving.value = true;
        try {
          const { status, data } = await S.request("/api/quota/reset", {
            method: "POST",
            body: JSON.stringify({ channel: "direct", id: target }),
          });
          if (status === 401) return;
          if (!data.ok) return S.toast("没重置", "error", data.message || `HTTP ${status}`);
          if (selected.value === target && detail.value) {
            detail.value.quota = data.quota || detail.value.quota;
          }
          const item = allUsers.value.find((entry) => entry.id === target);
          if (item) item.quota = data.quota || item.quota;
          S.toast("已重置今日计数", "success");
        } catch (err) {
          S.toast("没重置", "error", String(err));
        } finally {
          saving.value = false;
        }
      }

      // ---------------------------------------------------------- 元信息与删除

      function applyMeta(data) {
        if (detail.value && data.meta) {
          detail.value.meta = data.meta;
          aliasDraft.value = data.meta.alias || "";
        }
        if (data.view) view.value = data.view;
      }

      async function saveAlias() {
        if (!selected.value || saving.value || !aliasDirty.value) return;
        saving.value = true;
        try {
          const { status, data } = await S.request("/api/directs/meta", {
            method: "POST",
            body: JSON.stringify({ user: selected.value, alias: aliasDraft.value.trim() }),
          });
          if (status === 401) return;
          if (!data.ok) return S.toast("备注名没保存", "error", data.message || `HTTP ${status}`);
          applyMeta(data);
          S.toast("已保存备注名", "success");
        } catch (err) {
          S.toast("备注名没保存", "error", String(err));
        } finally {
          saving.value = false;
        }
      }

      async function setAccess(access) {
        if (!selected.value || saving.value) return;
        const value = access || "default";
        if (value === accessValue.value) return;
        saving.value = true;
        try {
          const { status, data } = await S.request("/api/directs/meta", {
            method: "POST",
            body: JSON.stringify({
              user: selected.value,
              access: value,
              account: detail.value?.account || accountId.value,
            }),
          });
          if (status === 401) return;
          if (!data.ok) return S.toast("访问档位没保存", "error", data.message || `HTTP ${status}`);
          applyMeta(data);
          S.toast("访问档位已更新", "success");
        } catch (err) {
          S.toast("访问档位没保存", "error", String(err));
        } finally {
          saving.value = false;
        }
      }

      async function deleteUser() {
        if (!selected.value || saving.value) return;
        const target = selected.value;
        saving.value = true;
        try {
          const { status, data } = await S.request("/api/directs/delete", {
            method: "POST",
            body: JSON.stringify({ user: target, account: accountId.value }),
          });
          if (status === 401) return;
          if (!data.ok) return S.toast("没删掉", "error", data.message || `HTTP ${status}`);
          if (data.view) view.value = data.view;
          extraUsers.value = extraUsers.value.filter((item) => item.id !== target);
          if (selected.value === target) selected.value = "";
          S.toast("已删除这个单聊", "success", "角色预设绑定、私聊覆盖、会话记忆与聊天记录已清理");
        } catch (err) {
          S.toast("没删掉", "error", String(err));
        } finally {
          saving.value = false;
        }
      }

      function goRecords() {
        location.hash = "#/records";
      }

      function goBilling() {
        location.hash = "#/billing";
      }

      // ---------------------------------------------------------- 监听

      watch(selected, (id) => {
        aliasDraft.value = "";
        session.value = null;
        chatMessages.value = [];
        chatTotal.value = 0;
        chatHasMore.value = false;
        chatError.value = "";
        chatStick = true;
        recordOpen.value = false;
        if (!id) {
          detail.value = null;
          sectionDrafts.value = {};
          stopPolling();
          return;
        }
        activeSection.value = "";
        loadDetail(id);
        if (activeTab.value === "chat") {
          loadChat();
          startPolling();
        } else if (activeTab.value === "session") {
          loadSession();
        }
      });

      watch(recordOpen, (open) => {
        if (open) return;
        record.value = null;
        recordId.value = "";
      });

      watch(activeTab, (tab) => {
        if (!selected.value) return;
        if (tab === "chat") {
          if (!chatMessages.value.length) loadChat();
          else scrollChatToBottom();
          startPolling();
          return;
        }
        stopPolling();
        if (tab === "session") loadSession();
      });

      watch(
        () => Boolean(detail.value),
        (ready) => {
          if (ready && activeTab.value === "chat" && chatMessages.value.length) scrollChatToBottom();
        },
      );

      onMounted(() => {
        load();
        loadProfiles();
      });

      onBeforeUnmount(() => {
        stopPolling();
      });

      return {
        view, detail, loading, detailLoading, saving, error, query,
        accounts, accountId, accountOptions, selectAccount,
        users, allUsers, filtered, selectUser, manualOpenid, openManual,
        shortId, userLabel, initialOf,
        isDefault, editable, presets, defaultPresetOptions, bindingOptions,
        directFields, globalDraft, defaultPresetDraft, dirtyCount, defaultFieldValue, setDefaultField,
        resetDefaults, saveDefaults, effectiveDefaultSummary,
        directSections, activeSection, currentSection, sectionOptions, coreFields, advancedFields,
        sectionDrafts, totalOverrideCount, userDirtyCount, valueOf, isOverridden, toggleField, setField,
        advancedOpen, saveConfig, resetConfig, setPreset,
        quota, quotaStatus, resetQuota,
        selectedMeta, selectedName, accessValue, accessOptions: ACCESS_OPTIONS, aliasDraft, aliasDirty,
        saveAlias, setAccess, deleteUser, goRecords, goBilling, refresh,
        session, sessionTurns, sessionTurnCount, loadSession, resetSession, fmtTtl,
        activeTab,
        chatMessages, chatTotal, chatHasMore, chatEnabled, chatLoading, chatOlder, chatError,
        chatScroller, loadChat, loadOlderChat, onChatScroll, clearChat, chatClock, chatDay, showChatDay,
        chatAvatar, chatImage, chatText, onChatImageLoad, openBubble, bubbleClickable, bubbleTitle,
        recordOpen, recordId, record, recordLoading,
        S,
      };
    },
    template: `
      <div class="gm-shell">
        <aside class="gm-side">
          <div class="gm-account-switch">
            <span class="gm-account-label">账号</span>
            <n-select
              size="small"
              :value="accountId"
              :options="accountOptions"
              :disabled="accounts.length <= 1"
              @update:value="selectAccount"
            />
          </div>
          <div class="gm-side-head">
            <n-input v-model:value="query" size="small" placeholder="搜索备注、昵称或 openid" clearable />
            <n-button quaternary size="small" :loading="loading" @click="refresh">刷新</n-button>
          </div>

          <div class="list-scroll gm-list">
            <div
              class="gm-item"
              :class="{ 'is-active': isDefault }"
              role="button"
              tabindex="0"
              :aria-current="isDefault ? 'true' : undefined"
              @click="selectUser('')"
              @keydown.enter.prevent="selectUser('')"
              @keydown.space.prevent="selectUser('')"
            >
              <div class="gm-avatar is-default">默</div>
              <div class="gm-item-main">
                <div class="gm-item-row">
                  <span class="gm-item-title">所有单聊 · 默认</span>
                </div>
                <div class="gm-item-sub">没单独设置的私聊都按这里</div>
              </div>
            </div>

            <div
              v-for="user in filtered"
              :key="user.id"
              class="gm-item"
              :class="{ 'is-active': user.id === selected }"
              role="button"
              tabindex="0"
              :aria-current="user.id === selected ? 'true' : undefined"
              @click="selectUser(user.id)"
              @keydown.enter.prevent="selectUser(user.id)"
              @keydown.space.prevent="selectUser(user.id)"
            >
              <div class="gm-avatar">{{ initialOf(userLabel(user)) }}</div>
              <div class="gm-item-main">
                <div class="gm-item-row">
                  <span class="gm-item-title truncate">{{ userLabel(user) }}</span>
                  <n-tag v-if="user.access === 'block'" size="tiny" type="error" :bordered="false">已屏蔽</n-tag>
                  <n-tag v-else-if="user.access === 'allow'" size="tiny" type="success" :bordered="false">白名单</n-tag>
                  <n-tag v-if="user.quota && user.quota.downgraded" size="tiny" type="warning" :bordered="false">已降级</n-tag>
                  <n-tag v-if="user.override_count" size="tiny" type="info" :bordered="false">
                    {{ user.override_count }} 项覆盖
                  </n-tag>
                </div>
                <div class="gm-item-sub">
                  <span>{{ user.preset_name || '默认角色预设' }}</span>
                  <span v-if="user.messages"> · {{ S.fmtNumber(user.messages) }} 条</span>
                  <span v-if="user.turn_count"> · {{ user.turn_count }} 轮</span>
                </div>
              </div>
            </div>

            <div v-if="query && !filtered.length" class="empty-line" style="margin-top: 10px">没有匹配的单聊</div>
          </div>

          <div class="gm-add">
            <n-input v-model:value="manualOpenid" size="tiny" placeholder="手填用户 openid" @keyup.enter="openManual" />
            <n-button size="tiny" secondary :disabled="!manualOpenid.trim()" @click="openManual">打开</n-button>
          </div>
        </aside>

        <section class="gm-main">
          <n-alert v-if="error" type="error" :bordered="false">{{ error }}</n-alert>

          <div v-if="isDefault" class="stack">
            <n-card size="small" title="单聊全局默认">
              <template #header-extra>
                <span class="muted" style="font-size: 11.5px">没单独设置的私聊按这里生效</span>
              </template>
              <div class="stack">
                <div class="gm-fields">
                  <gm-field
                    v-for="field in directFields"
                    :key="field.path || field.key"
                    :field="field"
                    :value="defaultFieldValue(field)"
                    :toggleable="false"
                    @update:value="(v) => setDefaultField(field, v)"
                  />
                </div>

                <n-divider style="margin: 2px 0" />

                <div class="row" style="gap: 10px; align-items: flex-end; flex-wrap: wrap">
                  <div style="min-width: 240px; flex: 1; max-width: 360px">
                    <div class="muted" style="font-size: 11.5px; margin-bottom: 4px">单聊默认角色预设</div>
                    <n-select
                      size="small"
                      v-model:value="defaultPresetDraft"
                      :options="defaultPresetOptions"
                    />
                  </div>
                  <n-button size="small" :loading="saving" @click="resetDefaults">撤销改动</n-button>
                  <n-button type="primary" size="small" :loading="saving" :disabled="!dirtyCount" @click="saveDefaults">
                    保存默认值
                  </n-button>
                </div>

                <div
                  v-if="effectiveDefaultSummary"
                  class="surface-grid"
                  style="padding: 10px 12px; border: 1px solid var(--line); border-radius: 8px"
                >
                  <div>
                    <span class="muted" style="font-size: 11px; display: block">生效预设</span>
                    <span>{{ effectiveDefaultSummary.presetName }}</span>
                  </div>
                  <div>
                    <span class="muted" style="font-size: 11px; display: block">对话模型</span>
                    <span class="mono">{{ effectiveDefaultSummary.chatModel }}</span>
                  </div>
                  <div>
                    <span class="muted" style="font-size: 11px; display: block">超量降级</span>
                    <span>{{ effectiveDefaultSummary.downgradeText }}</span>
                  </div>
                </div>
                <div class="muted" style="font-size: 11.5px">单聊跳过接话筛选。</div>
              </div>
            </n-card>
          </div>

          <div v-else-if="detail" class="stack">
            <n-card size="small" class="gm-head-card">
              <template #header>
                <div class="gm-head">
                  <div class="gm-avatar is-large">{{ initialOf(selectedName) }}</div>
                  <div class="gm-head-text">
                    <div class="gm-head-title">{{ selectedName }}</div>
                    <div class="mono muted" style="font-size: 11px">{{ detail.user || selected }}</div>
                    <div class="row row-wrap" style="gap: 8px; margin-top: 4px; align-items: center">
                      <n-tag v-if="detail.meta && detail.meta.nickname" size="tiny" :bordered="false">
                        昵称 {{ detail.meta.nickname }}
                      </n-tag>
                      <span class="muted" style="font-size: 11.5px">归属账号 {{ detail.account || '—' }}</span>
                      <span class="muted" style="font-size: 11.5px">
                        最近活跃 {{ S.fmtClock(detail.meta && detail.meta.last_seen_at) }}
                      </span>
                    </div>
                  </div>
                </div>
              </template>
              <template #header-extra>
                <div class="row row-wrap" style="gap: 6px; align-items: center">
                  <n-select
                    size="tiny"
                    :value="accessValue"
                    :options="accessOptions"
                    :loading="saving"
                    style="width: 104px"
                    @update:value="setAccess"
                  />
                  <n-button size="tiny" quaternary @click="goRecords">回复记录</n-button>
                  <n-button size="tiny" quaternary @click="goBilling">费用</n-button>
                  <n-popconfirm @positive-click="deleteUser">
                    <template #trigger>
                      <n-button size="tiny" quaternary type="error">删除这个单聊</n-button>
                    </template>
                    删除后不可撤销：角色预设绑定、私聊覆盖、会话记忆、聊天记录与配额都会一起清掉。
                  </n-popconfirm>
                  <n-button quaternary size="tiny" :loading="detailLoading" @click="refresh">刷新</n-button>
                </div>
              </template>

              <div class="row row-wrap" style="gap: 8px; align-items: center">
                <span class="muted" style="font-size: 11.5px">备注名</span>
                <n-input
                  v-model:value="aliasDraft"
                  size="small"
                  placeholder="备注名"
                  clearable
                  style="max-width: 280px"
                  @keyup.enter="saveAlias"
                />
                <n-button size="small" secondary :loading="saving" :disabled="!aliasDirty" @click="saveAlias">
                  保存备注
                </n-button>
              </div>
            </n-card>

            <n-card size="small" class="gm-tabs-card">
              <n-tabs v-model:value="activeTab" type="line" animated pane-style="padding-top: 14px">
                <n-tab-pane name="chat">
                  <template #tab>
                    <span>聊天记录</span>
                    <n-tag v-if="chatTotal" size="tiny" :bordered="false" style="margin-left: 6px">{{ S.fmtNumber(chatTotal) }}</n-tag>
                  </template>

                  <div class="stack">
                    <div class="row-between gm-chat-bar">
                      <span class="muted" style="font-size: 12px">
                        最近 {{ S.fmtNumber(chatMessages.length) }} 条<template v-if="chatTotal > chatMessages.length"> · 共 {{ S.fmtNumber(chatTotal) }} 条</template>
                      </span>
                      <div class="row" style="gap: 6px">
                        <n-popconfirm @positive-click="clearChat">
                          <template #trigger>
                            <n-button size="tiny" quaternary type="error" :disabled="!chatMessages.length">清空</n-button>
                          </template>
                          清空这个单聊的聊天记录？只影响控制台这一页，归档随轮转自然淘汰。
                        </n-popconfirm>
                        <n-button size="tiny" quaternary :loading="chatLoading" @click="loadChat">刷新</n-button>
                      </div>
                    </div>

                    <n-alert v-if="!chatEnabled" type="info" :bordered="false">
                      聊天记录已关闭（webui.chat_capacity = 0）。
                    </n-alert>
                    <n-alert v-else-if="chatError" type="error" :bordered="false">{{ chatError }}</n-alert>

                    <div
                      ref="chatScroller"
                      class="gm-chat"
                      role="log"
                      aria-live="polite"
                      @scroll.passive="onChatScroll"
                    >
                      <div v-if="chatMessages.length" class="gm-chat-fill" aria-hidden="true"></div>
                      <div v-if="chatHasMore || chatOlder" class="gm-chat-more">
                        <template v-if="chatOlder">
                          <n-spin :size="13" />
                          <span class="muted" style="font-size: 11.5px">正在加载更早的消息…</span>
                        </template>
                        <n-button v-else size="tiny" quaternary @click="loadOlderChat">加载更早的消息</n-button>
                      </div>

                      <template v-for="(msg, index) in chatMessages" :key="msg.seq">
                        <div v-if="showChatDay(index)" class="gm-chat-day"><span>{{ chatDay(msg.ts) }}</span></div>
                        <div class="gm-chat-row" :class="{ 'is-bot': msg.role === 'bot' }">
                          <div class="gm-chat-avatar" :class="{ 'is-bot': msg.role === 'bot' }">{{ chatAvatar(msg) }}</div>
                          <div class="gm-chat-body">
                            <div class="gm-chat-meta">
                              <span class="gm-chat-name">{{ msg.name }}</span>
                              <span class="gm-chat-time">{{ chatClock(msg.ts) }}</span>
                            </div>
                            <div
                              class="gm-chat-bubble"
                              :class="{ 'is-bot': msg.role === 'bot', 'is-linked': bubbleClickable(msg) }"
                              :role="bubbleClickable(msg) ? 'button' : null"
                              :tabindex="bubbleClickable(msg) ? 0 : null"
                              :title="bubbleTitle(msg)"
                              @click="openBubble(msg)"
                              @keydown.enter.prevent="openBubble(msg)"
                            >
                              <div v-if="msg.quoted" class="gm-chat-quote">
                                <div class="gm-chat-quote-head">
                                  <span class="gm-chat-quote-name">{{ msg.quoted.sender || '引用' }}</span>
                                  <span v-if="msg.quoted.kind === 'record'" class="gm-chat-tag">聊天记录</span>
                                </div>
                                <div class="gm-chat-quote-text">{{ chatText(msg.quoted.text) || (msg.quoted.images ? '〔图片〕' : '（引用内容为空）') }}</div>
                                <div v-if="msg.quoted.images" class="muted" style="font-size: 10.5px">图片 {{ msg.quoted.images }} 张</div>
                              </div>
                              <span v-if="msg.voice" class="gm-chat-tag">语音</span>
                              <span v-if="msg.sticker" class="gm-chat-tag">表情</span>
                              <span v-if="chatText(msg.text)" class="gm-chat-text">{{ chatText(msg.text) }}</span>
                              <div v-if="msg.images && msg.images.length" class="gm-chat-images">
                                <template v-for="(url, imageIndex) in msg.images" :key="imageIndex">
                                  <a
                                    v-if="chatImage(url)"
                                    :href="chatImage(url)"
                                    target="_blank"
                                    rel="noopener noreferrer"
                                  >
                                    <img :src="chatImage(url)" alt="" loading="lazy" @load="onChatImageLoad" />
                                  </a>
                                </template>
                              </div>
                            </div>
                          </div>
                        </div>
                      </template>

                      <div v-if="!chatLoading && !chatMessages.length" class="empty-line">
                        还没有聊天记录：这个单聊收到消息后才会出现在这里。
                      </div>
                    </div>
                  </div>

                  <n-drawer v-model:show="recordOpen" placement="right" width="min(920px, 94vw)">
                    <n-drawer-content title="回复记录" closable>
                      <n-spin
                        v-if="recordLoading"
                        size="large"
                        style="display: block; margin: 60px auto; width: 40px"
                      />
                      <st-record-detail v-else-if="record" :record="record" />
                      <div v-else class="empty-line">这条回复记录不在了（可能已被挤掉或清空）。</div>
                    </n-drawer-content>
                  </n-drawer>
                </n-tab-pane>

                <n-tab-pane name="session">
                  <template #tab>
                    <span>会话记忆</span>
                    <n-tag v-if="sessionTurnCount" size="tiny" :bordered="false" style="margin-left: 6px">
                      {{ sessionTurnCount }}
                    </n-tag>
                  </template>

                  <div class="stack">
                    <div class="row-between" style="gap: 12px; align-items: center; flex-wrap: wrap">
                      <span class="muted" style="font-size: 12px">
                        当前轮数 {{ sessionTurnCount }} / {{ session && session.max_turns != null ? session.max_turns : '—' }}
                        · 总字符数 {{ S.fmtNumber(session && session.chars ? session.chars : 0) }}
                        · TTL 剩余 {{ fmtTtl(session && session.ttl_remaining_s) }}
                      </span>
                      <div class="row" style="gap: 6px">
                        <n-popconfirm @positive-click="resetSession">
                          <template #trigger>
                            <n-button size="tiny" quaternary type="error" :disabled="!sessionTurns.length">清空记忆</n-button>
                          </template>
                          清空这个单聊的会话记忆与按钮票据？不可撤销。
                        </n-popconfirm>
                        <n-button size="tiny" quaternary @click="loadSession">刷新</n-button>
                      </div>
                    </div>

                    <div v-if="!sessionTurns.length" class="empty-line">当前没有活跃会话记忆</div>
                    <div v-else class="stack" style="gap: 8px">
                      <div v-for="turn in sessionTurns" :key="turn.index" class="gm-field">
                        <div class="gm-field-head">
                          <n-tag size="tiny" :bordered="false" :type="turn.type">{{ turn.label }}</n-tag>
                        </div>
                        <div class="gm-chat-text" style="font-size: 12.5px">{{ turn.content }}</div>
                      </div>
                    </div>
                  </div>
                </n-tab-pane>

                <n-tab-pane name="config">
                  <template #tab>
                    <span>单聊配置</span>
                    <n-tag v-if="userDirtyCount" size="tiny" type="warning" :bordered="false" style="margin-left: 6px">
                      {{ userDirtyCount }}
                    </n-tag>
                  </template>

                  <div class="stack">
                    <div class="row-between" style="gap: 12px; align-items: flex-end; flex-wrap: wrap">
                      <div style="min-width: 220px; flex: 1; max-width: 360px">
                        <div class="muted" style="font-size: 11.5px; margin-bottom: 4px">角色预设</div>
                        <n-select
                          size="small"
                          :value="detail.preset || ''"
                          :options="bindingOptions"
                          :loading="saving"
                          @update:value="setPreset"
                        />
                      </div>
                    </div>

                    <div
                      class="surface-grid"
                      style="padding: 10px 12px; border: 1px solid var(--line); border-radius: 8px; display: block"
                    >
                      <div class="row-between" style="gap: 8px; align-items: center; flex-wrap: wrap">
                        <div class="row" style="gap: 8px; align-items: center; flex-wrap: wrap">
                          <span style="font-weight: 600; font-size: 12.5px">
                            今日对话：{{ quota.used || 0 }} / {{ quota.max_turns || 0 }}
                          </span>
                          <n-tag size="tiny" :bordered="false" :type="quotaStatus.type">{{ quotaStatus.label }}</n-tag>
                        </div>
                        <n-popconfirm @positive-click="resetQuota">
                          <template #trigger>
                            <n-button size="tiny" quaternary :loading="saving">重置今日计数</n-button>
                          </template>
                          重置这个单聊今天的已用对话轮数？
                        </n-popconfirm>
                      </div>
                    </div>

                    <div v-if="directSections.length > 1" class="row-between" style="gap: 12px; align-items: flex-end; flex-wrap: wrap">
                      <div style="min-width: 220px; flex: 1; max-width: 360px">
                        <div class="muted" style="font-size: 11.5px; margin-bottom: 4px">配置段</div>
                        <n-select v-model:value="activeSection" size="small" :options="sectionOptions" />
                      </div>
                      <span class="muted" style="font-size: 11.5px">共 {{ totalOverrideCount }} 项单聊覆盖</span>
                    </div>

                    <n-alert v-if="!editable" type="warning" :bordered="false">
                      私聊配置未就绪（救援模式），现在只能看全局值。
                    </n-alert>

                    <div class="gm-fields">
                      <gm-field
                        v-for="field in coreFields"
                        :key="field.path || field.key"
                        :field="field"
                        :value="valueOf(field)"
                        :overridden="isOverridden(field)"
                        @toggle="toggleField(field)"
                        @update:value="(v) => setField(field, v)"
                      />
                    </div>

                    <div v-if="advancedFields.length" class="advanced-block" style="margin-top: 4px">
                      <button class="advanced-toggle" type="button" :aria-expanded="String(advancedOpen)" @click="advancedOpen = !advancedOpen">
                        <span class="caret" :class="{ 'is-open': advancedOpen }">›</span>
                        更多参数<span class="advanced-count">{{ advancedFields.length }}</span>
                      </button>
                      <div v-show="advancedOpen" class="gm-fields" style="margin-top: 8px">
                        <gm-field
                          v-for="field in advancedFields"
                          :key="field.path || field.key"
                          :field="field"
                          :value="valueOf(field)"
                          :overridden="isOverridden(field)"
                          @toggle="toggleField(field)"
                          @update:value="(v) => setField(field, v)"
                        />
                      </div>
                    </div>

                    <div class="gm-tab-actions">
                      <n-tag size="tiny" :bordered="false" :type="totalOverrideCount ? 'info' : 'default'">
                        {{ totalOverrideCount ? totalOverrideCount + ' 项覆盖' : '全部继承全局' }}
                      </n-tag>
                      <n-popconfirm @positive-click="resetConfig">
                        <template #trigger>
                          <n-button size="small" quaternary>恢复全部继承</n-button>
                        </template>
                        清掉这个单聊的全部覆盖？之后它重新跟随全局默认。
                      </n-popconfirm>
                      <n-button type="primary" size="small" :loading="saving" :disabled="!userDirtyCount || !editable" @click="saveConfig">
                        保存本单聊配置
                      </n-button>
                    </div>
                  </div>
                </n-tab-pane>
              </n-tabs>
            </n-card>
          </div>

          <div v-else-if="detailLoading" class="empty-line" style="padding: 40px 0">读取这个单聊…</div>
          <div v-else class="empty-line">选一个单聊</div>
        </section>
      </div>
    `,
  };

  S.views = S.views || {};
  S.views.directs = StDirectsView;
})();
