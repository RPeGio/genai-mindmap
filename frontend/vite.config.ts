import { defineConfig } from 'vitest/config';
import vue from '@vitejs/plugin-vue';
import tailwindcss from '@tailwindcss/vite';

export default defineConfig({
  plugins: [vue(), tailwindcss()],
  server: {
    proxy: { '/api': 'http://127.0.0.1:8000' },
    // 原子写保存（编辑器、格式器、agent 的改文件工具都一样）会在被改文件的**旁边**
    // 建一个 `.<文件名>.<pid>.<uuid>.tmpdir/` 再 rename。Windows 上 chokidar 刚把这个
    // 临时目录挂上 watch，它就被 rename 掉了，于是 `EBUSY: resource busy and locked`
    // 直接把 dev server 打死（不是热更新失败，是整个进程退出，日志里那串 exit code 1）。
    // 这不是"偶尔抖一下"：改一次文件崩一次。所以把这些临时目录整类排除掉。
    watch: {
      ignored: ['**/.*.tmpdir/**', '**/*.tmp'],
    },
  },
  test: {
    environment: 'jsdom',
  },
});
