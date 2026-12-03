<script setup lang="ts">
import { computed, ref } from 'vue';

import { mergedCharCount, MAX_INPUT_CHARS, MAX_SOURCES, SOURCE_LABELS, sourceWarning } from '../sources/input';
import { useMindMapStore } from '../stores/mindmap';
import { useSourcesStore } from '../stores/sources';
import type { SourceItem } from '../stores/sources';

/**
 * **材料清单**：这次生成带着哪几份材料，每份的解析状态、能看什么、能删什么。
 *
 * 对话框里那排芯片（`ChatDock.vue` 的 `.material-chip`）是**速览**：一行、横向滚、
 * 放不下就省略。它答不了"这份缺了几页""这份被哪些节点用上了""删了会不会连库里
 * 一起删"。这些问题的答案以前在左栏那块常驻材料区里，那块为了给画布腾 320px 被
 * 删掉了（`5b4058c`），于是**能力跟着界面一起消失**——✕ 只调 `remove`（"这一轮不
 * 用它"），库里的那份再也删不掉，被导图引用时也没有反向入口。这个面板把那几件事
 * 接回来，入口挂在芯片行右端，只对"要看清这批材料"的人展开。
 *
 * 它不负责添加材料：添加只有两条路（芯片行左边的回形针、语音键），都在对话框里。
 * 这里多一个入口就等于多一条"为什么这里也能加、那里也能加"的岔路。
 */

const store = useMindMapStore();
const sources = useSourcesStore();

/**
 * 折叠时的那个计数只说明"这次带着几份"。有东西在解析时说"2/3 就绪"——那是一个
 * 会自己变的数，用户不用点开就知道还没轮到最后一份。
 */
const parsing = computed(() => sources.items.some(item => item.state === 'parsing' || item.state === 'queued'));
const ready = computed(() => sources.readySources.length);

/** 关着的时候不挂任何会写 store 的子结构：面板只渲染清单，别的一律不做。 */
const open = ref(false);

const generating = computed(() => store.busy);
const charCount = computed(() => mergedCharCount(sources.readySources));
const problem = computed(() => sources.materialProblem);

/** 有导图时才谈"这份来源有没有被引用"——还没生成就摆黄字等于催用户做下一步。 */
const showRefState = computed(() => !!store.content);

function refCount(sourceId: string): number {
  return store.refIndex.counts[sourceId] ?? 0;
}

function refHits(sourceId: string) {
  return store.refIndex.hits[sourceId] ?? [];
}

/**
 * 「彻底删除」为什么要点两次。
 *
 * 材料被导图引用时后端先回 409（`detail.cited_by`）：删掉之后那几张图里的引用会
 * 变成「来源原文不可用」，而且不可恢复。那句代价必须落在**这个按钮**上——弹一个
 * 与清单脱节的确认框，用户点"确定"时并不知道自己删的是哪一份。
 */
function deleteLabel(item: SourceItem): string {
  if (item.deleteState === 'busy') return '删除中…';
  return item.deleteState === 'armed' ? '确认彻底删除' : '彻底删除';
}
</script>

<template>
  <details v-if="sources.items.length" class="material-panel" :open="open" @toggle="open = ($event.target as HTMLDetailsElement).open">
    <summary class="material-panel-summary" data-test="material-panel-toggle">
      <span>这次的材料</span>
      <span class="count">{{ ready }}/{{ sources.items.length }}</span>
      <span v-if="parsing" class="hint">解析中…</span>
      <span v-else-if="problem" class="hint is-warn">{{ problem }}</span>
    </summary>

    <div class="material-panel-body">
      <ul aria-label="待生成来源" class="material-list">
        <li v-for="item in sources.items" :key="item.key" data-test="material-row">
          <div class="row-head">
            <span class="kind">{{ SOURCE_LABELS[item.kind] }}</span>
            <span class="name" :title="item.label">{{ item.label }}</span>
            <button
              type="button"
              class="link"
              :aria-label="`从本轮移除 ${item.label}`"
              title="这次生成不用它；材料还在知识库里，下次还能用"
              :disabled="generating"
              @click="sources.remove(item.key)"
            >从本轮移除</button>
          </div>

          <p v-if="item.state === 'queued'" class="meta">等待解析…</p>
          <p v-else-if="item.state === 'parsing'" class="meta" aria-live="polite">
            正在解析…已等待 {{ item.seconds }} 秒
          </p>

          <template v-else-if="item.state === 'ready' && item.source">
            <p class="meta is-ok">
              已就绪 · {{ Array.from(item.source.text?.trim() ?? '').length }} 字
              <span v-if="item.source.parsed_pages != null"> · {{ item.source.parsed_pages }} 页</span>
              <span v-if="item.source.duration_seconds != null"> · {{ Math.round(item.source.duration_seconds) }} 秒</span>
            </p>

            <p v-if="sources.inLibrary(item)" class="meta actions">
              <span class="badge">已在知识库</span>
              <button
                type="button"
                class="link"
                :class="item.deleteState === 'armed' ? 'is-armed' : ''"
                :title="item.deleteState === 'armed'
                  ? '再点一次就永久删除，不可恢复'
                  : '从知识库永久删除这份材料，不可恢复（被导图引用时会先问一次）'"
                :disabled="generating || item.deleteState === 'busy'"
                @click="sources.forget(item.key)"
              >{{ deleteLabel(item) }}</button>
              <span v-if="item.deleteState === 'armed'" class="is-armed-text">再点一次即永久删除，不可恢复。</span>
            </p>

            <p v-if="item.error" role="alert" class="meta is-warn">{{ item.error }}</p>
            <p v-if="sourceWarning(item.source)" role="alert" class="meta is-warn">
              {{ sourceWarning(item.source) }}
            </p>

            <details class="meta">
              <summary class="link">查看正文</summary>
              <p class="body">{{ item.source.text }}</p>
            </details>

            <template v-if="showRefState">
              <details v-if="refCount(item.source.id)" class="meta">
                <summary class="link">被 {{ refCount(item.source.id) }} 个节点引用</summary>
                <ul class="hits">
                  <li v-for="hit in refHits(item.source.id)" :key="hit.id">
                    <button
                      type="button"
                      class="link"
                      :title="hit.path.join(' / ')"
                      @click="store.locate(hit.id)"
                    >{{ hit.label }}</button>
                  </li>
                </ul>
              </details>
              <p v-else class="meta is-warn">这份来源没有被任何节点引用——生成时可能没用上。</p>
            </template>
          </template>

          <template v-else-if="item.state === 'failed'">
            <p role="alert" class="meta is-warn">{{ item.error }}</p>
            <button type="button" class="link" :disabled="generating" @click="sources.retry(item.key)">重试解析</button>
          </template>
        </li>
      </ul>

      <p class="meta summary-line" :class="charCount > MAX_INPUT_CHARS ? 'is-warn' : ''">
        合并后 {{ charCount }} / {{ MAX_INPUT_CHARS }} 字（含分隔换行）· 最多 {{ MAX_SOURCES }} 份
      </p>
      <p v-if="sources.error" role="alert" class="meta is-warn">{{ sources.error }}</p>
      <p class="meta" data-test="source-actions-legend">
        「从本轮移除」= 这次生成不用它，材料还在知识库里；「彻底删除」= 从知识库永久删除，不可恢复。
      </p>
      <p class="meta">来源正文仅在本页保留；保存导图会保留来源摘要。</p>
    </div>
  </details>
</template>

<style scoped>
.material-panel {
  margin: 0 8px 4px;
  border: 1px solid var(--color-line);
  border-radius: 8px;
  background: rgb(255 255 255 / 0.62);
  font-size: var(--text-2xs);
  color: var(--color-ink-soft);
}

.material-panel-summary {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 4px 8px;
  cursor: pointer;
  list-style: none;
  font-weight: 600;
}

.material-panel-summary::-webkit-details-marker {
  display: none;
}

.material-panel-summary .count {
  font-variant-numeric: tabular-nums;
  color: var(--color-ink-mute);
  font-weight: 400;
}

.material-panel-summary .hint {
  color: var(--color-ink-mute);
  font-weight: 400;
}

.material-panel-summary .hint.is-warn {
  color: var(--color-warn);
}

.material-panel-body {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 45vh;
  overflow-y: auto;
  padding: 0 8px 8px;
}

.material-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.material-list > li {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 6px;
  border: 1px solid var(--color-line);
  border-radius: 6px;
  background: rgb(255 255 255 / 0.8);
}

.row-head {
  display: flex;
  align-items: center;
  gap: 6px;
}

.row-head .kind {
  flex: none;
  padding: 0 3px;
  border: 1px solid var(--color-line);
  border-radius: 3px;
  color: var(--color-ink-mute);
}

.row-head .name {
  min-width: 0;
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 500;
}

.badge {
  padding: 0 4px;
  border-radius: 3px;
  background: rgb(15 23 42 / 0.06);
  color: var(--color-ink-mute);
}

.meta {
  margin: 0;
  color: var(--color-ink-mute);
  line-height: 1.5;
}

.meta.is-ok {
  color: var(--color-accent-deep);
}

.meta.is-warn {
  color: var(--color-warn);
}

.meta.actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.is-armed-text {
  color: #b91c1c;
}

.link {
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--color-ink-soft);
  font: inherit;
  text-decoration: underline;
  text-decoration-color: var(--color-line-strong);
  cursor: pointer;
}

.link:hover:not(:disabled) {
  color: var(--color-ink);
}

.link.is-armed {
  color: #b91c1c;
  font-weight: 600;
}

.link:disabled {
  opacity: 0.5;
  cursor: default;
}

.body {
  max-height: 160px;
  margin: 4px 0 0;
  overflow-y: auto;
  white-space: pre-wrap;
  word-break: break-word;
  color: var(--color-ink-soft);
}

.hits {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin: 2px 0 0;
  padding-left: 12px;
  list-style: disc;
}

.hits .link {
  text-align: left;
  word-break: break-word;
}

.summary-line {
  font-variant-numeric: tabular-nums;
}
</style>
