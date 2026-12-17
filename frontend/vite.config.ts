import { fileURLToPath, URL } from 'node:url'

import vue from '@vitejs/plugin-vue'
import AutoImport from 'unplugin-auto-import/vite'
import Components from 'unplugin-vue-components/vite'
import { ElementPlusResolver } from 'unplugin-vue-components/resolvers'
import { defineConfig, loadEnv } from 'vite'

// esbuild 是 Go 进程，默认会随依赖规模持续增长；内存紧张的机器上主动限高，
// 让它提前回收，避免叠加 Node 堆把 Windows 提交内存顶满（VirtualAlloc errno=1455）。
process.env.GOMEMLIMIT ??= '1GiB'

// 开发期把 /api、/auth 代理到后端，避免跨域；生产由 Nginx 统一代理。
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  const target = env.VITE_API_PROXY_TARGET || 'http://127.0.0.1:8000'

  return {
    plugins: [
      vue(),
      // Element Plus 按需引入：模板组件与 ElMessage 等 API 自动导入，避免整包进入首屏
      AutoImport({
        resolvers: [ElementPlusResolver()],
        dts: 'src/auto-imports.d.ts',
      }),
      Components({
        resolvers: [ElementPlusResolver()],
        dts: 'src/components.d.ts',
      }),
    ],
    resolve: {
      alias: {
        '@': fileURLToPath(new URL('./src', import.meta.url)),
      },
    },
    // 首次启动一次性预构建全部依赖：避免访问懒加载页面时反复触发
    // “new dependencies optimized → reloading”，也避免多次 esbuild 打包叠加占用内存。
    optimizeDeps: {
      // 依赖预构建不生成 sourcemap：产物体积和 esbuild 打包内存占用都明显下降
      esbuildOptions: {
        sourcemap: false,
      },
      include: [
        'vue',
        'vue-router',
        'pinia',
        'axios',
        'echarts/core',
        'echarts/charts',
        'echarts/components',
        'echarts/renderers',
        'element-plus/es',
        'element-plus/es/components/base/style/css',
        'element-plus/es/components/config-provider/style/css',
        'element-plus/es/components/container/style/css',
        'element-plus/es/components/main/style/css',
        'element-plus/es/components/header/style/css',
        'element-plus/es/components/aside/style/css',
        'element-plus/es/components/menu/style/css',
        'element-plus/es/components/menu-item/style/css',
        'element-plus/es/components/loading/style/css',
        'element-plus/es/components/empty/style/css',
        'element-plus/es/components/pagination/style/css',
        'element-plus/es/components/table/style/css',
        'element-plus/es/components/table-column/style/css',
        'element-plus/es/components/card/style/css',
        'element-plus/es/components/form/style/css',
        'element-plus/es/components/form-item/style/css',
        'element-plus/es/components/input/style/css',
        'element-plus/es/components/select/style/css',
        'element-plus/es/components/option/style/css',
        'element-plus/es/components/date-picker/style/css',
        'element-plus/es/components/dialog/style/css',
        'element-plus/es/components/input-number/style/css',
        'element-plus/es/components/message-box/style/css',
        'element-plus/es/components/radio-group/style/css',
        'element-plus/es/components/radio-button/style/css',
        'element-plus/es/components/button/style/css',
        'element-plus/es/components/tag/style/css',
        'element-plus/es/components/descriptions/style/css',
        'element-plus/es/components/descriptions-item/style/css',
        'element-plus/es/components/upload/style/css',
        'element-plus/es/components/message/style/css',
      ],
    },
    server: {
      port: 5173,
      // 端口被占用时直接报错，避免悄悄起第二个 dev server 并发预构建同一份依赖缓存
      strictPort: true,
      proxy: {
        '/api': { target, changeOrigin: true },
        '/auth': { target, changeOrigin: true },
        '/healthz': { target, changeOrigin: true },
      },
    },
    build: {
      outDir: 'dist',
      sourcemap: false,
    },
  }
})
