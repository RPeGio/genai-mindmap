import type { ModelSettings } from '../../src/api/types';

/**
 * 模型设置接口的 fetch 桩（`/api/settings/model`）。
 *
 * **为什么它必须存在**：对话框上那颗「深度思考」读的是设置里的「思考强度」
 * （`settings.reasoning_effort`，`off` = 关），所以组件一挂载就会去拉一次
 * `GET /settings/model`。在那之前任何 `mount(App)` 的用例都会被这颗按钮带出一条
 * 真 fetch——没有被接住的 URL 会落到各用例自己的兜底分支上（那里通常是"生成流"
 * 或 `runs` 详情），于是多出一条请求、甚至一条假的运行记录。
 *
 * 之前各用例是各自在 fetch 桩里补一个 `/settings/model` 分支；现在统一到这里，
 * 与 `prefs-stub` / `optimization-stub` 同一套写法。
 */

/** 默认档位：`low`。与界面上那颗按钮"默认就是开"对应（`off` 之外一律算开）。 */
export const SETTINGS_STUB_EFFORT = 'low';

/** 五个内置档位，与后端 `store.DEFAULT_EFFORT_OPTIONS` 同值。 */
export const SETTINGS_STUB_EFFORT_OPTIONS = ['off', 'low', 'medium', 'high', 'max'];

export function isSettingsRequest(url: string): boolean {
  return url.includes('/settings/model');
}

/**
 * 一份"配好了、能生成、档位是 low"的设置。
 *
 * 只填界面真会读的字段；其余给形状正确的最小值，避免用例为了一个不关心字段去
 * 编造语义。
 */
export function modelSettings(extra: Partial<ModelSettings> = {}): ModelSettings {
  return {
    base_url: 'https://api.example.test/v1',
    base_url_source: 'saved',
    api_key_masked: '…test',
    api_key_source: 'saved',
    api_key_set: true,
    model: 'test-model',
    model_source: 'saved',
    deep_model: '',
    deep_model_source: 'unset',
    deep_model_effective: 'test-model-deep',
    llm_mode: 'live',
    reasoning_effort: SETTINGS_STUB_EFFORT,
    reasoning_effort_options: SETTINGS_STUB_EFFORT_OPTIONS,
    configured: true,
    can_edit_instance: false,
    instance: null,
    updated_at: '2026-01-01T00:00:00.000Z',
    // 2026-12-04 新增：默认形态是"有自己密钥、本站有免费档但没开偏好"。
    prefer_free: false,
    api_key_saved: true,
    free_tier_available: false,
    free_quota_remaining: null,
    ...extra,
  };
}

/**
 * 按 method 回复设置接口。
 *
 * `PUT` 回的是"保存之后再读一遍"的那份：后端把改动合并进库再返回整个对象，
 * 所以桩也把请求体合进去，面板才看得见自己刚写的那一格变了。
 *
 * 第一个参数只为了与 `prefsReply` / `optimizationReply` 那几个桩调用形状一致
 * （各调用点都先取 `url`），这里不需要它。
 */
export function settingsReply(
  _url: string,
  init: RequestInit | undefined,
  current: ModelSettings = modelSettings(),
): Response {
  if ((init?.method ?? 'GET').toUpperCase() === 'PUT') {
    const body = JSON.parse(String(init?.body ?? '{}')) as Partial<ModelSettings>;
    return {
      ok: true,
      status: 200,
      json: async () => ({ ...current, ...body, changed: true }),
    } as unknown as Response;
  }
  return { ok: true, status: 200, json: async () => current } as unknown as Response;
}
