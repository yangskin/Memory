// Run with: node --test tests/unit/test_shared_page_rendering.cjs
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const page = readFileSync(join(__dirname, '../../web/shared.html'), 'utf8');
function section(start, end) {
  return page.slice(page.indexOf(start), page.indexOf(end, page.indexOf(start)));
}
const context = vm.createContext({});
vm.runInContext(
  section('  function fmtTime(', '  function pickText(') +
  section('  function typeClass(', '  function boardMatches('), context
);
const post = (content, isRoot = true) => context.renderBoardPost({
  post_type: 'note', status: 'open', content
}, isRoot);
const body = html => html.match(/<div class="body">([\s\S]*?)<\/div><\/div>$/)[1];

test('board JSON quotes and ampersands are escaped once', () => {
  const html = body(post('{"protocol":"example/1","state":"running & ready"}'));
  assert.equal(html, '{&quot;protocol&quot;:&quot;example/1&quot;,&quot;state&quot;:&quot;running &amp; ready&quot;}');
  assert.ok(!html.includes('&amp;quot;'));
});

test('board preserves plain text, blank lines, indentation and Markdown literally in roots and replies', () => {
  const text = '# 原始标题\n\n  **明文** `代码`\n[链接](https://example.com)\n&lt;原始实体&gt;';
  const expected = '# 原始标题\n\n  **明文** `代码`\n[链接](https://example.com)\n&amp;lt;原始实体&amp;gt;';
  assert.equal(body(post(text)), expected);
  assert.equal(body(post(text, false)), expected);
  assert.match(page, /\.board-post \.body \{[^}]*white-space: pre-wrap;[^}]*overflow-wrap: anywhere;/);
});

test('board displays untrusted HTML as text without creating executable tags', () => {
  const html = body(post('<img src=x onerror="alert(1)">\n<script>alert(2)</script>'));
  assert.ok(!html.includes('<img'));
  assert.ok(!html.includes('<script'));
  assert.ok(html.includes('&lt;img src=x onerror=&quot;alert(1)&quot;&gt;'));
});

test('brief Markdown escapes normal text and fenced code once while retaining formatting', () => {
  const html = context.renderMarkdown('# "标题" & <b>\n- **"内容"**\n```json\n{"key":"<script>"}\n```');
  assert.ok(html.includes('<h1>&quot;标题&quot; &amp; &lt;b&gt;</h1>'));
  assert.ok(html.includes('<li><strong>&quot;内容&quot;</strong></li>'));
  assert.ok(html.includes('{&quot;key&quot;:&quot;&lt;script&gt;&quot;}'));
  assert.ok(!html.includes('&amp;quot;'));
  assert.ok(!html.includes('<script>'));
});

function health(overrides = {}) {
  return { protocol: 'memory.hub-health/1', device: '测试设备', observed_at: new Date().toISOString(),
    services: { bridge: { state: 'running' }, receiver: { state: 'running' }, replies: { state: 'running' } },
    ...overrides };
}
function execution(instances, overrides = {}) {
  return { protocol: 'memory.codex-execution/1', device: '测试设备', observed_at: new Date().toISOString(),
    coverage: instances.length ? 'bound' : 'unbound', instances, ...overrides };
}
function instance(state, report) {
  return { task: '海克斯检查', thread_id: 'hidden-thread', execution: { state, checked_at: new Date().toISOString() }, reported: report };
}
test('health cards show only Chinese service summaries and no raw metadata', () => {
  const html = post(JSON.stringify(health({ runtime_signature: 'hidden-signature' })));
  assert.match(html, /设备：测试设备/);
  assert.match(html, /派发运行中；接收运行中；回信运行中/);
  // 执行情况只由 codex-execution 卡片展示，服务卡片不重复。
  assert.ok(!html.includes('任务：'));
  for (const raw of ['protocol', 'runtime_signature', 'hidden-signature', 'hub-health', '未解决']) assert.ok(!html.includes(raw));
});
test('legacy health payloads with embedded execution do not duplicate task lines', () => {
  const html = body(post(JSON.stringify(health({ codex_execution: { instances: [instance('running')] } }))));
  assert.match(html, /派发运行中/);
  assert.ok(!html.includes('海克斯检查'));
});
test('current task reports and abnormal service states remain readable', () => {
  const service = body(post(JSON.stringify(health({ services: { bridge: { state: 'backoff' } } }))));
  assert.match(service, /派发异常退出，等待重试/);
  const html = body(post(JSON.stringify(execution([instance('waiting_for_user', {
    freshness: 'current_turn', reported_at: new Date().toISOString(), step: '已完成源码检查', blocker: '等待确认'
  })]))));
  assert.match(html, /海克斯检查 · 等待用户/);
  assert.match(html, /进度：已完成源码检查/);
  assert.match(html, /阻塞：等待确认/);
  assert.ok(!html.includes('hidden-thread'));
});
test('stale and previous-turn reports cannot imply a running task', () => {
  for (const freshness of ['stale', 'previous_turn']) {
    const html = body(post(JSON.stringify(execution([instance('idle', {
      freshness, reported_at: new Date().toISOString(), step: '正在构建', blocker: '旧阻塞'
    })]))));
    assert.match(html, /海克斯检查 · 空闲/);
    assert.match(html, /旧进度已过时/);
    assert.ok(!html.includes('正在构建'));
    assert.ok(!html.includes('旧阻塞'));
  }
});
test('expired observations and missing fields are explicit instead of healthy', () => {
  const html = body(post(JSON.stringify(health({ observed_at: '2000-01-01T00:00:00Z' }))));
  assert.match(html, /状态已过期/);
  assert.ok(!html.includes('运行中'));
  assert.match(body(post('{"protocol":"memory.hub-health/1"}')), /状态已过期/);
  const unknown = body(post(JSON.stringify(execution([instance('new-state')]))));
  assert.match(unknown, /海克斯检查 · 状态未知/);
  assert.match(body(post(JSON.stringify(execution([])))), /未绑定对话，执行状态未知/);
});
test('execution-only cards are summarized and untrusted report text is escaped', () => {
  const html = post(JSON.stringify({ protocol: 'memory.codex-execution/1', device: '<img src=x>',
    observed_at: new Date().toISOString(), instances: [instance('running', {
      freshness: 'current_turn', reported_at: new Date().toISOString(), step: '<script>alert(1)</script>'
    })] }));
  assert.match(html, /海克斯检查 · 运行中/);
  assert.ok(!html.includes('<script>'));
  assert.ok(!html.includes('<img'));
  assert.match(html, /&lt;script&gt;/);
});

test('truncated automatic health messages never expose raw JSON', () => {
  const html = context.renderBoardPost({ author_agent_id: 'hub-health', content: '{"protocol":"memory.hub-health/1", "signature": "secret' }, true);
  assert.match(html, /数据不完整/);
  assert.ok(!html.includes('signature'));
});

test('device status stays separate from message filters, headings, and counts', () => {
  const elements = { boardArea: {}, boardFilter: { value: 'resolved' }, boardSearch: { value: '不匹配' },
    boardTotal: {}, boardOpen: {}, boardResolved: {}, statusArea: { hidden: true }, statusBody: {} };
  context.window = {};
  context.document = { getElementById: id => elements[id] };
  vm.runInContext(section('  function boardMatches(', '  var TASK_COLORS'), context);
  const row = { channel: 'hub-health', device_name: '测试设备', author_auth_id: 'hidden-auth',
    updated_at: new Date().toISOString(), expires_at: new Date(Date.now() + 300000).toISOString(),
    content: JSON.stringify(health({ codex_execution: { instances: [instance('idle')] } })) };
  const executionRow = { channel: 'codex-execution', device_name: '测试设备', author_auth_id: 'hidden-auth',
    updated_at: new Date().toISOString(), expires_at: new Date(Date.now() + 300000).toISOString(),
    content: JSON.stringify(execution([instance('idle')])) };
  const message = { post_id: 'message-post', thread_id: 'message-thread', status: 'open', content: '普通留言' };
  context.renderBoard({ items: [message] });
  context.renderDeviceStatus({ items: [row, executionRow] });
  assert.equal(elements.statusArea.hidden, false);
  assert.match(elements.statusBody.innerHTML, /海克斯检查 · 空闲/);
  // 同一设备的执行情况只出现一次（来自 codex-execution），服务卡片里的旧内嵌副本不再渲染。
  assert.equal(elements.statusBody.innerHTML.split('海克斯检查').length - 1, 1);
  assert.ok(!elements.statusBody.innerHTML.includes('hidden-thread'));
  assert.ok(!elements.statusBody.innerHTML.includes('hidden-auth'));
  assert.ok(!elements.statusBody.innerHTML.includes('protocol'));
  assert.match(elements.boardArea.innerHTML, /没有符合当前筛选的留言/);
  assert.equal(elements.boardTotal.textContent, 1);
  assert.equal(elements.boardOpen.textContent, 1);
  assert.equal(elements.boardResolved.textContent, 0);

  elements.boardFilter.value = 'all';
  elements.boardSearch.value = '';
  context.renderBoard({ items: [message] });
  assert.match(elements.boardArea.innerHTML, /普通留言/);
  assert.ok(!elements.boardArea.innerHTML.includes('海克斯检查'));
  // 留言刷新不会清掉独立的设备状态区。
  assert.equal(elements.statusArea.hidden, false);

  // 只有状态时，留言区仍为空；状态响应为空或无效时必须清理上一次的快照。
  context.renderBoard({ items: [] });
  assert.match(elements.boardArea.innerHTML, /留言板为空/);
  assert.equal(elements.boardTotal.textContent, 0);
  context.renderDeviceStatus({});
  assert.equal(elements.statusArea.hidden, true);
  assert.equal(elements.statusBody.innerHTML, '');
  context.renderDeviceStatus({ items: [{ channel: 'other', content: '普通文本' }] });
  assert.equal(elements.statusArea.hidden, true);
  assert.equal(elements.statusBody.innerHTML, '');
  // 已知通道但内容损坏时显示“数据不完整”，不泄露原文。
  context.renderDeviceStatus({ items: [{ channel: 'codex-execution', content: '{"protocol":"memory.codex-execution/1", "x": "secret' }] });
  assert.match(elements.statusBody.innerHTML, /数据不完整/);
  assert.ok(!elements.statusBody.innerHTML.includes('secret'));
});


test('status schemas accept producer namespaces without binding to a consumer project', () => {
  // 旧生产方样本分片构造；公开源码不保存消费项目标识。
  for (const namespace of ['memory', 'tenant-a', 'org.device', 'p1' + '11']) {
    const html = body(post(JSON.stringify(health({ protocol: namespace + '.hub-health/1' }))));
    assert.match(html, /派发运行中；接收运行中；回信运行中/);
    const execution = body(post(JSON.stringify({ protocol: namespace + '.codex-execution/1',
      device: '测试设备', observed_at: new Date().toISOString(), instances: [instance('idle')] })));
    assert.match(execution, /海克斯检查 · 空闲/);
    assert.ok(!execution.includes('通讯：'));
  }
});

test('unknown versions, types, and malformed namespaces remain ordinary escaped messages', () => {
  for (const protocol of [null, 123, ['memory.hub-health/1'], 'memory.hub-health/2',
    'memory.other/1', '.hub-health/1', 'bad namespace.hub-health/1', 'memory..hub-health/1',
    'memory.hub-health/1-extra', 'memory.hub-health/1\n', '<img>.hub-health/1']) {
    const content = JSON.stringify(health({ protocol }));
    assert.equal(context.boardStatusPayload({ content }), null);
    const html = body(post(content));
    assert.ok(html.includes('&quot;protocol&quot;'));
    assert.ok(!html.includes('<img>'));
    assert.ok(!html.includes('通讯：'));
  }
});

function bootDashboard({ token = 'test-token', failFirstFeed = false, deviceStatus = 200, freshness = {},
                         monitor, task = {}, detail = {} } = {}) {
  const elements = {};
  for (const match of page.matchAll(/id="([^"]+)"/g)) {
    elements[match[1]] = {
      textContent: '', innerHTML: '', value: '', style: {}, listeners: {},
      classList: { add() {}, remove() {} },
      addEventListener(name, callback) { this.listeners[name] = callback; },
      querySelectorAll() { return []; },
      querySelector() { return null; },
      insertAdjacentHTML(position, html) { this.innerHTML = html + this.innerHTML; }
    };
  }
  elements.boardFilter.value = 'all';
  const tabs = [...page.matchAll(/data-tab="([^"]+)"/g)].map(([,tab]) => ({
    dataset: {tab}, classList: { add() {}, remove() {} },
    addEventListener(name, listener) { this[name] = listener; }
  }));
  elements.taskStateFilter.value = 'working';
  const requests = [], intervals = [], graphs = [];
  let feedCalls = 0;
  const sandbox = vm.createContext({
    window: { location: { hash: token ? '#token=' + token : '', pathname: '/shared', search: '' } },
    document: { getElementById: id => elements[id] || null,
      querySelectorAll: selector => selector === '.tab' ? tabs : [], documentElement: {} },
    history: { replaceState() { sandbox.window.location.hash = ''; } },
    URLSearchParams,
    setInterval(callback, delay) { intervals.push({ callback, delay }); return intervals.length; },
    clearInterval() {},
    getComputedStyle: () => ({ getPropertyValue: () => '#111' }),
    fetch(url, options) {
      requests.push({ url, options });
      let payload;
      if (url === '/v1/shared-feed') {
        if (failFirstFeed && feedCalls++ === 0) return Promise.reject(new Error('network unavailable'));
        payload = { project_id: 'test-project', events: [], brief: null, freshness };
      } else if (url === '/v1/shared-board') {
        payload = { items: [] };
      } else if (url === '/v1/shared-device-status') {
        if (deviceStatus !== 200) return Promise.resolve({ status: deviceStatus, json: () => Promise.resolve({}) });
        payload = { items: [{ channel: 'hub-health', device_name: '测试设备', updated_at: new Date().toISOString(),
          expires_at: new Date(Date.now() + 300000).toISOString(), content: JSON.stringify(health()) }] };
      } else if (url.startsWith('/v1/shared-device-status?view=monitor')) {
        return Promise.resolve(monitor(url));
      } else if (url.includes('/tasks?')) {
        payload = { items: [{ task_id: 'task-1', title: 'Example task', state: 'active', ...task }], total: 1 };
      } else if (url.includes('/tasks/task-1')) {
        payload = { ok: true, task: { task_id: 'task-1', title: 'Example task', links: {}, attempts: [], submissions: [], reviews: [], ...detail } };
      } else if (url.includes('/task-events?')) {
        payload = { events: [{ task_id: 'task-1', event_type: 'created', seq: 1 }] };
      } else {
        throw new Error('Unexpected request: ' + url);
      }
      return Promise.resolve({ status: 200, json: () => Promise.resolve(payload) });
    }
  });
  vm.runInContext(page.match(/<script>([\s\S]*?)<\/script>/)[1], sandbox);
  return {
    sandbox, elements, requests, intervals, graphs,
    openTab(id) { tabs.find(tab => tab.dataset.tab === id).click(); },
    loadRenderer() {
      sandbox.cytoscape = options => {
        graphs.push(options);
        return { on() {}, destroy() {}, resize() {}, fit() {} };
      };
      elements.taskRenderer.listeners.load();
    }
  };
}
const settleDashboard = () => new Promise(resolve => setImmediate(resolve));

test('monitor loads one read-only page on demand and refreshes that same page', async () => {
  const stamp = new Date().toISOString();
  const monitor = url => {
    const second = url.includes('cursor=PC-A');
    return {status: 200, json: () => ({
      view: 'monitor', generated_at: stamp, next_cursor: second ? null : 'PC-A',
      items: [{ device_name: second ? 'PC-B' : 'PC-A', updated_at: stamp, freshness: 'fresh',
        services: {receiver: 'running', replies: 'running'}, last_poll_at: stamp,
        capacity: {state:'busy', blocked_count:3, checked_at:stamp},
        platforms: {harness: {state:'waiting', reason:'harness_model_rate_limited', queued:2, failures:1,
          task_id:'demo-task', checked_at: stamp, retry_at: stamp}, codex:{state:'executing'},
          codebuddy:{state:'approval'}, workbuddy:{state:'idle'}},
        deliveries: {pending:1, waiting:2, attention:3, delivered:4} }]
    })};
  };
  const app = bootDashboard({monitor});
  const requests = () => app.requests.filter(r => r.url.includes('view=monitor'));
  await settleDashboard();
  assert.equal(requests().length, 0);
  app.openTab('monitorPanel');
  await settleDashboard();
  const first = app.elements.monitorDevices.innerHTML;
  for (const text of ['PC-A', '执行容量 占用中', '阻塞单 3', 'Harness · 等待中', '模型限流', '排队 2', '连续失败 1', '计划重试', '上次轮询',
    'Codex · 执行中', 'CodeBuddy · 待确认', 'WorkBuddy · 空闲', '需核对 3', '已送达 4', '查找任务 demo-task'])
    assert.ok(first.includes(text), text);
  assert.equal(app.elements.monitorNext.disabled, false);
  app.elements.monitorNext.listeners.click();
  await settleDashboard();
  app.intervals[0].callback();
  await settleDashboard();
  assert.match(app.elements.monitorDevices.innerHTML, /PC-B/);
  assert.equal(app.elements.monitorNext.disabled, true);
  assert.deepEqual(requests().map(r => r.url.split('monitor')[1]), ['', '&cursor=PC-A', '&cursor=PC-A']);
  app.elements.monitorBack.listeners.click();
  await settleDashboard();
  assert.match(app.elements.monitorDevices.innerHTML, /PC-A/);
  app.openTab('taskPanel');
  app.intervals[0].callback();
  await settleDashboard();
  assert.equal(requests().length, 4);
  assert.ok(requests().every(r => r.options.headers.Authorization === 'Bearer test-token' &&
    !r.options.body && !r.options.method && !r.url.includes('test-token')));
});

test('expired, conflicting or stopped snapshots never imply current execution or expose raw content', async () => {
  const now = new Date().toISOString();
  const row = {device_name:'PC', updated_at: now, freshness:'fresh',
    services:{receiver:'running', replies:'running'}, deliveries:{delivered:500},
    capacity:{state:'free',blocked_count:1,checked_at:'2000-01-01T00:00:00Z'},
    platforms:{codex:{state:'executing', reason:'private', task_id:'private'}}, content:'private'};
  let payload = {view:'monitor', generated_at:now, items:[
    {...row, freshness:'conflict'}, {...row, freshness:'stale'}, {...row, updated_at:'2000-01-01T00:00:00Z'},
    {...row, services:{receiver:'stopped', replies:'stopped'}},
    {...row, device_name:'<img>', platforms:{codex:{state:'private', reason:'private'}}, deliveries:null}
  ]};
  const app = bootDashboard({monitor: () => ({status:200, json: () => payload})});
  app.openTab('monitorPanel');
  await settleDashboard();
  const html = app.elements.monitorDevices.innerHTML;
  assert.match(html, /同名设备记录冲突/);
  assert.match(html, /快照已过期/);
  assert.match(html, /原因未知/);
  assert.match(html, /&lt;img&gt;/);
  assert.match(html, /执行容量 待核实/);
  assert.doesNotMatch(html, /执行容量 空闲|阻塞单 1|执行中|已送达|private|<img>/);
  payload = {items:[row]}; // 旧版 API 忽略 view 参数，不能把原始行当作监控摘要。
  app.intervals[0].callback();
  await settleDashboard();
  assert.match(app.elements.monitorDevices.innerHTML, /无法读取运行快照/);
  assert.equal(app.elements.accessNotice.textContent, '共享链接验证通过');
});

test('selected task refreshes when the version or latest activity changes, even beyond 200 events', async () => {
  const task = {version:1, last_activity_at:'first'};
  const detail = {};
  const app = bootDashboard({task, detail});
  const calls = () => app.requests.filter(r => r.url.includes('/tasks/task-1')).length;
  await settleDashboard();
  app.intervals[0].callback();
  await settleDashboard();
  assert.equal(calls(), 1);
  task.version++;
  app.intervals[0].callback();
  await settleDashboard();
  assert.equal(calls(), 2);
  task.last_activity_at = 'newer';
  detail.events_total = 231;
  detail.recent_events = [{task_id:'task-1', seq:231, event_type:'latest'}];
  app.intervals[0].callback();
  await settleDashboard();
  assert.equal(calls(), 3);
  assert.match(app.elements.taskEvents.innerHTML, /显示最近 1 条，共 231 条事件/);
  assert.match(app.elements.taskEvents.innerHTML, /latest/);
});

test('dashboard shows actual brief job state after refresh instead of treating all lag as running', async () => {
  for (const [state, label] of Object.entries({
    ready: '已同步', pending: '等待整理', running: '整理中',
    budget_exceeded: '等待额度', retrying: '生成失败，等待重试',
    failed: '简报生成失败', stalled: '简报处理超时', unavailable: '简报未调度'
  })) {
    const dashboard = bootDashboard({ freshness: {
      project_brief_lag_events: state === 'ready' ? 0 : 2,
      project_brief_status: { state, retry_at: state === 'budget_exceeded' ? '2026-11-07T00:00:00Z' : null }
    } });
    await settleDashboard();
    assert.equal(dashboard.elements.statusPill.textContent, label);
    if (state === 'budget_exceeded') {
      assert.match(dashboard.elements.freshness.innerHTML, /预算不足/);
      assert.match(dashboard.elements.freshness.innerHTML, /计划尝试时间/);
      assert.match(dashboard.elements.freshness.innerHTML, /非完成时间/);
      dashboard.intervals[0].callback();
      await settleDashboard();
      assert.equal(dashboard.elements.statusPill.textContent, '等待额度');
    }
  }
});

test('legacy lag without job status does not claim a worker is running', async () => {
  const dashboard = bootDashboard({ freshness: { project_brief_lag_events: 6503 } });
  await settleDashboard();
  assert.equal(dashboard.elements.statusPill.textContent, '简报状态未知');
});

test('dashboard authenticates and loads data before the deferred graph renderer is available', async () => {
  const dashboard = bootDashboard();
  await settleDashboard();
  const { elements, requests, graphs } = dashboard;
  assert.match(page, /<script[^>]*\bdefer\b[^>]*src="\/assets\/cytoscape\.min\.js"/);
  assert.equal(elements.accessNotice.textContent, '共享链接验证通过');
  assert.ok(requests.some(request => request.url === '/v1/shared-board'));
  assert.match(elements.taskDetail.innerHTML, /Example task/);
  assert.match(elements.taskEvents.innerHTML, /created/);
  assert.match(elements.taskLineageArea.innerHTML, /正在加载任务图形组件/);
  assert.equal(graphs.length, 0);
  dashboard.loadRenderer();
  assert.equal(graphs.length, 1);
  assert.equal(graphs[0].elements[0].data.id, 'task:task-1');
  assert.equal(elements.taskLineageArea.innerHTML, '');
});

test('failed graph download leaves board, task details and timeline usable', async () => {
  for (const failBeforeData of [true, false]) {
    const dashboard = bootDashboard();
    if (!failBeforeData) await settleDashboard();
    dashboard.elements.taskRenderer.listeners.error();
    await settleDashboard();
    assert.match(dashboard.elements.taskLineageArea.innerHTML, /任务图形组件加载失败/);
    assert.match(dashboard.elements.taskDetail.innerHTML, /Example task/);
    assert.match(dashboard.elements.taskEvents.innerHTML, /created/);
    assert.equal(dashboard.elements.accessNotice.textContent, '共享链接验证通过');
  }
});

test('renderer loaded before data still renders the selected task', async () => {
  const dashboard = bootDashboard();
  dashboard.loadRenderer();
  await settleDashboard();
  assert.equal(dashboard.graphs.length, 1);
  assert.match(dashboard.elements.taskEvents.innerHTML, /created/);
});

test('first request failure does not disable automatic retry', async () => {
  const dashboard = bootDashboard({ failFirstFeed: true });
  await settleDashboard();
  assert.match(dashboard.elements.accessNotice.textContent, /network unavailable/);
  assert.equal(dashboard.intervals.length, 1);
  assert.equal(dashboard.intervals[0].delay, 30000);
  dashboard.intervals[0].callback();
  await settleDashboard();
  assert.equal(dashboard.elements.accessNotice.textContent, '共享链接验证通过');
  assert.match(dashboard.elements.taskDetail.innerHTML, /Example task/);
});

test('missing token is reported without starting authenticated requests or polling', () => {
  const dashboard = bootDashboard({ token: '' });
  assert.match(dashboard.elements.accessNotice.textContent, /链接中没有 Token/);
  assert.equal(dashboard.requests.length, 0);
  assert.equal(dashboard.intervals.length, 0);
});

test('dashboard loads device status from its own endpoint and hides it when unavailable', async () => {
  const dashboard = bootDashboard();
  await settleDashboard();
  const statusRequest = dashboard.requests.find(request => request.url === '/v1/shared-device-status');
  assert.ok(statusRequest);
  assert.match(statusRequest.options.headers.Authorization, /^Bearer test-token$/);
  assert.equal(dashboard.elements.statusArea.hidden, false);
  assert.match(dashboard.elements.statusBody.innerHTML, /设备：测试设备/);

  // 服务端尚未升级（404）时只隐藏状态区，留言与任务照常可用。
  const legacy = bootDashboard({ deviceStatus: 404 });
  await settleDashboard();
  assert.equal(legacy.elements.statusArea.hidden, true);
  assert.equal(legacy.elements.accessNotice.textContent, '共享链接验证通过');
  assert.match(legacy.elements.taskDetail.innerHTML, /Example task/);
});
