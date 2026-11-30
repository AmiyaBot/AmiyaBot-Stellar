// 构建 vendor：输出 IIFE 单文件 + 预压缩副本。
// 产物入库，Docker 与部署机都不需要 node；升级依赖后重跑 `npm run build`。
import { build } from "esbuild";
import { createHash } from "node:crypto";
import { readFile, stat, writeFile } from "node:fs/promises";
import { gzipSync } from "node:zlib";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const outputDir = path.resolve(here, "../src/stellar/webui/assets/vendor");
const outputFile = path.join(outputDir, "naive-ui.js");

await build({
  entryPoints: [path.join(here, "entry.js")],
  outfile: outputFile,
  bundle: true,
  format: "iife",
  globalName: "StellarVendor",
  platform: "browser",
  target: ["es2020"],
  minify: true,
  legalComments: "none",
  define: {
    // 不写这一条会保留 Vue 与 Naive 的开发分支，产物翻倍
    "process.env.NODE_ENV": '"production"',
    __VUE_OPTIONS_API__: "true",
    __VUE_PROD_DEVTOOLS__: "false",
    __VUE_PROD_HYDRATION_MISMATCH_DETAILS__: "false",
  },
});

const raw = await readFile(outputFile);
const gzipped = gzipSync(raw, { level: 9 });
await writeFile(`${outputFile}.gz`, gzipped);

const digest = createHash("sha256").update(raw).digest("hex").slice(0, 12);
const size = (await stat(outputFile)).size;
console.log(
  `vendor: ${(size / 1024).toFixed(0)} KiB, gzip ${(gzipped.length / 1024).toFixed(0)} KiB, sha256 ${digest}`,
);
