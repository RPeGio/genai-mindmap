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
  if (!id) {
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

async function toggleOpen(): Promise<void> {
  open.value = !open.value;
  if (open.value) await load();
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
  if (!id || !name || acting.value) return;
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
  if (!id || acting.value) return;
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
  <section class="text-xs" aria-label="成员">
    <button
      type="button"
      data-test="members-toggle"
      class="flex w-full items-start justify-between gap-2 rounded-md border border-slate-200 bg-slate-50 px-2 py-1 text-left"
      :aria-expanded="open"
      @click="toggleOpen"
    >
      <span class="min-w-0 flex-1">
        <span class="font-medium text-slate-600">成员</span>
        <span
          v-if="view"
          data-test="members-headline"
          class="mt-0.5 block truncate text-[11px] text-slate-400"
        >· {{ members.length }} 人能看见这张图</span>
      </span>
      <span class="shrink-0 text-[11px] text-slate-400">{{ open ? '收起' : '展开' }}</span>
    </button>

    <div v-show="open" class="mt-2 flex flex-col gap-2">
      <p v-if="!mapId" data-test="members-unsaved" class="leading-relaxed text-slate-500">
        这张图还没保存过。保存之后才能给别人授权——成员挂在导图 id 上。
      </p>

      <template v-else>
        <p v-if="busy" data-test="members-busy" class="text-slate-400">正在读取…</p>

        <p v-else-if="error" data-test="members-error" class="leading-relaxed text-rose-600">
          {{ error }}
        </p>

        <template v-if="view">
          <ul class="flex flex-col divide-y divide-slate-100">
            <li
              v-for="item in members"
              :key="item.owner_id"
              data-test="members-row"
              class="flex items-center gap-2 py-1"
            >
              <span class="min-w-0 flex-1 break-words leading-relaxed text-slate-700">
                {{ labelOf(item.name, item.is_owner, item.is_me) }}
              </span>
              <span
                data-test="members-role"
                class="shrink-0 rounded bg-slate-100 px-1 text-[11px] text-slate-600"
                :title="ROLE_HINTS[item.role]"
              >{{ ROLE_LABELS[item.role] }}</span>
              <button
                v-if="removable(item.owner_id, item.is_owner)"
                type="button"
                data-test="members-revoke"
                class="shrink-0 text-[11px] text-slate-500 hover:text-rose-600"
                @click="revoke(item.owner_id)"
              >收回</button>
            </li>
          </ul>

          <p
            v-if="members.length === 1"
            data-test="members-only-owner"
            class="leading-relaxed text-slate-500"
          >
            现在只有创建者能动这张图。加一个人进来，他就能改——这就是"两个人各改一次"的前提。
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
            <label class="text-[11px] text-slate-500" for="members-username">加一个已注册的账号</label>
            <div class="flex items-center gap-1">
              <input
                id="members-username"
                v-model="username"
                data-test="members-username"
                type="text"
                autocomplete="off"
                placeholder="对方注册时用的账号名"
                class="min-w-0 flex-1 rounded border border-slate-200 px-1 py-0.5 text-[11px]"
              >
              <select
                v-model="role"
                data-test="members-role-select"
                class="shrink-0 rounded border border-slate-200 px-1 py-0.5 text-[11px]"
                :title="ROLE_HINTS[role]"
              >
                <option v-for="value in (['read', 'write', 'manage'] as MemberRole[])" :key="value" :value="value">
                  {{ ROLE_LABELS[value] }}
                </option>
              </select>
              <button
                type="submit"
                data-test="members-grant"
                class="shrink-0 rounded border border-slate-300 px-1.5 py-0.5 text-[11px] text-slate-700 disabled:opacity-50"
                :disabled="acting || !username.trim()"
              >加</button>
            </div>
            <p class="text-[11px] leading-relaxed text-slate-400">{{ ROLE_HINTS[role] }}。</p>
          </form>

          <p
            v-else
            data-test="members-readonly"
            class="leading-relaxed text-[11px] text-slate-400"
          >
            只有创建者与「可管理」成员能改这份名单。
          </p>
        </template>
      </template>
    </div>
  </section>
</template>
