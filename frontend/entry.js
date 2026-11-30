// 前端依赖的唯一入口：把 Vue（含模板编译器）与 Naive UI 挂成全局，
// 业务代码用普通 <script> 顺序加载，不经过打包。
// 用 `vue/dist/vue.esm-bundler.js` 才能编译写在字符串里的模板；换 runtime 版本页面会白屏。
import * as Vue from "vue/dist/vue.esm-bundler.js";
import naiveComponents from "naive-ui";
import { darkTheme, dateZhCN, useDialog, useLoadingBar, useMessage, useNotification, zhCN } from "naive-ui";

// 默认导出只含组件表；hooks 与主题必须单独取，合并成一个对象给业务代码用。
window.Vue = Vue;
window.naive = {
  ...naiveComponents,
  darkTheme,
  dateZhCN,
  useDialog,
  useLoadingBar,
  useMessage,
  useNotification,
  zhCN,
};
