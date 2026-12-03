<script setup lang="ts">
/**
 * 成员：**这张图谁能读 / 写 / 管**。
 *
 * ## 它回答的问题与账本不是一件事
 *
 * `EditLedger` 答"这张图改过什么"（过去），这一块答"现在谁能动它"（当下）。两者都住
 * 右抽屉、都默认收起、都只在展开时发请求——右侧那一列是"这张图的元信息"，而它们是
 * 元信息里问法最不相同的两块。
 *
 * ## 这是协作五环第 ② 环的**全部界面**
 *
 * 这一环的产品变化只有一句："被授权的人能改你的图。" 所以这一块只做三件事：看名单、
 * 授权一个已注册用户、收回他的授权。**不做**搜索、批量、邀请链接、转让——每一样都要
 * 另一套判据（`docs/SCOPE.md` §3.1.5）。
 *
 * ## 下发的按钮不构成权限
 *
 * `canManage` 只是**不给没有权限的人画按钮**，判据在服务端（`_access_verdict`）。
 * 这里判错的后果是"多画了一个按钮、点下去 403"，不是"放行了"。反过来若把它当成判据
 * （比如靠它决定要不要显示某张图），错的方向就变成越权——所以它只用来 `v-if` 按钮。
 *
 * ## `read` 一档为什么在界面上照常显示
 *
 * 它当期**不改变可达性**（读本来就共享），但它是"这个人被明确邀请过"的记录。把它藏
 * 起来会让"我明明加了他"变成一件查不到的事。
 */
import { computed, ref, watch } from 'vue';

import { ApiError } from '../api/client';
import {
  grantMindMapMember,
  listMindMapMembers,
  revokeMindMapMember,
} from '../api/client';
import type { MapMembers, MemberRole } from '../api/types';
import { useMindMapStore } from '../stores/mindmap';

const mindmap = useMindMapStore();

const open = ref(false);
const view = ref<MapMembers | null>(null);
const busy = ref(false);
const error = ref('');
/** 表单：要授权的账号名 + 档位。 */
const username = ref('');
const role = ref<MemberRole>('write');
const acting = ref(false);

const mapId = computed(() => mindmap.mapId);

/**
 * 本机导图（游客/离线保存的那张）：id 以 `local-` 开头，服务端根本没有这条记录。
 *
 * 用户反馈：右抽屉四块拿本机 id 去问服务端，全被 404 打成红字「导图不存在」。
 * 所以"本机图"必须和"未保存（无 id）"分开判——两者都不该发请求，但要说的话不一样：
 * 未保存是"还没保存"，本机图是"保存到了本机、但成员名单在服务端，这里没有"。
 */
const isLocalMap = computed(() => mapId.value?.startsWith('local-') === true);

/** 这一块在这张图上没有服务端数据可读：未保存与本机图都算。 */
const noServerData = computed(() => !mapId.value || isLocalMap.value);

const ROLE_LABELS: Record<MemberRole, string> = {
  read: '可读',
  write: '可写',
  manage: '可管理',
};

/** 档位的一句话说明：说清"这一档能做/不能做什么"，而不是复述名字。 */
const ROLE_HINTS: Record<MemberRole, string> = {
  read: '能看见这张图（别人本来也看得见），不能改',
  write: '能改这张图的内容——两个人各改一次从这里开始',
  manage: '还能删除这张图、改这份名单',
};

const members = computed(() => view.value?.members ?? []);

/** 我在这张图上的那一项。没有就说明我是"只是看得见"的人。 */
const mine = computed(() => members.value.find(item => item.is_me));
const canManage = computed(() => Boolean(mine.value && mine.value.role === 'manage'));

/** 名单里能不能动手改（创建者那一项永远不能收回）。 */
function removable(ownerId: string, isOwner: boolean | undefined): boolean {
  return canManage.value && !isOwner && !acting.value && Boolean(ownerId);
}

async function load(): Promise<void> {
  const id = mapId.value;
  // 未保存与本机图都短路：本机 id 送到服务端只会换回 404「导图不存在」，
  // 而那对用户毫无用处——它看着像故障，其实只是这张图不属于服务端的成员名单。
  if (!id || isLocalMap.value) {
    view.value = null;
    return;
  }
  busy.value = true;
  error.value = '';
  try {
    view.value = await listMindMapMembers(id);
  } catch (err) {
    // 读失败不抛给上层：这一块是抽屉里的一段，炸掉整抽屉比少一段糟得多。
    error.value = err instanceof ApiError ? err.message : String(err);
  } finally {
    busy.value = false;
  }
}

/**
 * `<details>` 的原生开合 → 组件状态。
 *
 * 名单只在**真展开**时才读：抽屉一挂载就问后端，等于每次开页面都多一个请求。
 * 原来这条判断写在按钮的 `toggleOpen` 里，换成 `<details>` 后必须挂到 `toggle` 上。
 */
async function syncOpen(event: Event): Promise<void> {
  const next = (event.target as HTMLDetailsElement).open;
  if (next === open.value) return;
  open.value = next;
  if (next) await load();
}

/**
 * 换图：收起状态下**什么都不发**（与账本同一条判断），展开着才重读。
 *
 * 收起时清空 `view` 是必须的：不清的话，展开那一刻会先闪一下上一张图的名单，
 * 而"这些人是谁"在一张图与另一张图之间几乎没有重叠——闪一下就会被当成真的。
 */
watch(mapId, id => {
  if (open.value && id) {
    void load();
    return;
  }
  view.value = null;
});

async function grant(): Promise<void> {
  const id = mapId.value;
  const name = username.value.trim();
  if (!id || isLocalMap.value || !name || acting.value) return;
  acting.value = true;
  error.value = '';
  try {
    // 服务端回的是**改完之后的整份名单**，直接用它重画：再发一次 GET 会读到别人的
    // 改动，于是界面显示的名单与你刚做的操作对不上。
    view.value = await grantMindMapMember(id, { username: name, role: role.value });
    username.value = '';
  } catch (err) {
    error.value = err instanceof ApiError ? err.message : String(err);
  } finally {
    acting.value = false;
  }
}

async function revoke(ownerId: string): Promise<void> {
  const id = mapId.value;
  if (!id || isLocalMap.value || acting.value) return;
  acting.value = true;
  error.value = '';
  try {
    view.value = await revokeMindMapMember(id, ownerId);
  } catch (err) {
    error.value = err instanceof ApiError ? err.message : String(err);
  } finally {
    acting.value = false;
  }
}

/** 名单里一行该念什么。创建者与"你"是两种不同的身份，可以同时成立。 */
function labelOf(name: string | null | undefined, isOwner: boolean | undefined,
                 isMe: boolean | undefined): string {
  const who = name || '（账号已删除）';
  const marks: string[] = [];
  if (isOwner) marks.push('创建者');
  if (isMe) marks.push('你');
  return marks.length ? `${who}（${marks.join(' · ')}）` : who;
}
</script>

<template>
  <!-- 外壳与「改动记录」同一套 `.fold`：抽屉底部并排四块折叠，样式必须一致。 -->
  <details
    class="fold"
    aria-label="成员"
    :open="open"
    @toggle="syncOpen"
  >
    <summary data-test="members-toggle">
      <span>成员</span>
      <span
        v-if="view"
        data-test="members-headline"
        class="fold-count min-w-0 truncate"
      >· {{ members.length }} 人能看见这张图</span>
    </summary>

    <div class="fold-body flex flex-col gap-2">
      <p v-if="noServerData" data-test="members-unsaved" class="leading-relaxed text-ink-mute">
        <template v-if="isLocalMap">本机导图不参与成员授权。保存到账号后才可以。</template>
        <template v-else>这张图还没保存过。保存之后才能给别人授权——成员挂在导图 id 上。</template>
      </p>

      <template v-else>
        <p v-if="busy" data-test="members-busy" class="text-slate-400">正在读取…</p>

        <p v-else-if="error" data-test="members-error" class="leading-relaxed text-danger">
          {{ error }}
        </p>

        <template v-if="view">
          <ul class="flex flex-col divide-y divide-line">
            <li
              v-for="item in members"
              :key="item.owner_id"
              data-test="members-row"
              class="flex items-center gap-2 py-1"
            >
              <span class="min-w-0 flex-1 break-words leading-relaxed text-ink-soft">
                {{ labelOf(item.name, item.is_owner, item.is_me) }}
              </span>
              <span
                data-test="members-role"
                class="shrink-0 rounded bg-hover px-1 text-[11px] text-ink-soft"
                :title="ROLE_HINTS[item.role]"
              >{{ ROLE_LABELS[item.role] }}</span>
              <button
                v-if="removable(item.owner_id, item.is_owner)"
                type="button"
                data-test="members-revoke"
                class="shrink-0 text-[11px] text-ink-mute hover:text-danger"
                @click="revoke(item.owner_id)"
              >收回</button>
            </li>
          </ul>

          <!--
            只有创建者时不必写一长段"这就是两个人各改一次的前提"——用户要的是能动手，
            不是被解释系统怎么运转。一行说清缺什么即可。
          -->
          <p
            v-if="members.length === 1"
            data-test="members-only-owner"
            class="leading-relaxed text-ink-mute"
          >
            现在只有创建者能动这张图。
          </p>

          <!--
            授权表单只对 `manage` 画出来。判据在服务端；这里只是不给没权限的人一个
            点下去必然失败的按钮。`canManage` 读的是服务端回的 `is_me` + `role`，
            不是前端自己算"我是不是创建者"——那会让"创建者"这个概念在两端各判一次。
          -->
          <form
            v-if="canManage"
            data-test="members-form"
            class="flex flex-col gap-1 border-t border-slate-100 pt-2"
            @submit.prevent="grant"
          >
            <label class="text-[11px] text-ink-mute" for="members-username">加一个已注册的账号</label>
            <div class="flex items-center gap-1">
              <input
                id="members-username"
                v-model="username"
                data-test="members-username"
                type="text"
                autocomplete="off"
                placeholder="对方注册时用的账号名"
                class="min-w-0 flex-1 rounded border border-line-strong px-1 py-0.5 text-[11px]"
              >
              <select
                v-model="role"
                data-test="members-role-select"
                class="shrink-0 rounded border border-line-strong px-1 py-0.5 text-[11px]"
                :title="ROLE_HINTS[role]"
              >
                <option v-for="value in (['read', 'write', 'manage'] as MemberRole[])" :key="value" :value="value">
                  {{ ROLE_LABELS[value] }}
                </option>
              </select>
              <button
                type="submit"
                data-test="members-grant"
                class="shrink-0 rounded border border-line-strong px-1.5 py-0.5 text-[11px] text-ink-soft disabled:opacity-50"
                :disabled="acting || !username.trim()"
              >加</button>
            </div>
            <p class="text-[11px] leading-relaxed text-ink-mute">{{ ROLE_HINTS[role] }}。</p>
          </form>

          <p
            v-else
            data-test="members-readonly"
            class="leading-relaxed text-[11px] text-ink-mute"
          >
            只有创建者与「可管理」成员能改这份名单。
          </p>
        </template>
      </template>
    </div>
  </details>
</template>
