// commissioning_print.js —— 调试记录 / 调试报告打印（2026-10-19）
// 设计：docs/system_design_commissioning_print.md（已拍板）。后端取数见 app/routers/commissioning_print.py。
//
// 约束（DEV_CODING_GUIDE）：
// · IIFE + 'use strict'，唯一出口 `window.CPrint`；跨模块调用写全名。
// · **零内联事件**：一律 `data-act="CPrint.fn"` + `data-ev`，由 inline_events.js 委托。
// · **零静态内联 style**：版式全走 index.css 的 `.cp-*`；缩放/高度用 CSSOM 赋值（不受 CSP 管）。
// · 带输入框的区域只重渲预览，不重渲编辑列表（保住输入焦点）。
(function (global) {
  'use strict';

  const RS = 'commissioning:read';
  const RP = 'commissioning:report';
  const MAX_MATRIX_COLS = 6;    // A4 横向：项目/标准列之外，每台至少 24mm 才放得下「✓ + 实测值」
  const MAX_MATRIX_ROWS = 11;   // A4 横向可用高 185mm；11 行 × 约 6.6mm + 抬头/图例/结论 ≈ 165mm
  const MAX_PICK = 200;         // 与后端 MAX_DEVICES 对齐：超了不静默截断，明确提示

  // 字段开关：只列**至少一个版式真的会渲染**的字段（否则就是死开关）
  const FIELD_DEFS = [
    ['project', '项目名称'], ['location', '安装位置'], ['performer', '调试人员'],
    ['sign', '签字栏'], ['qr', '二维码'], ['page', '页码'],
    // 🔴 2026-12-15（方案 v1.6.1 §7.6 要点 5）：段的装入/换下时间 + 「第 N 件 / 共 M 件」。
    //    实物码**不在此列**：凭证上少了实物码就等于没有凭证资格，故一律必印、不给开关。
    ['segment', '实物装拆时间'],
  ];
  /** 每个版式实际渲染哪些字段 —— 开关按它过滤并灰化。
   *  ⚠️ 新增字段时这里与渲染点必须同步，否则又会出现「点了没反应」。 */
  const TPL_FIELDS = {
    classic: ['project', 'location', 'performer', 'sign', 'qr', 'page', 'segment'],
    wide: ['project', 'location', 'performer', 'sign', 'qr', 'page', 'segment'],
    minimal: ['project', 'location', 'performer', 'sign', 'page', 'segment'],
    matrix: ['project', 'sign', 'qr', 'page'],
  };

  const S = {
    loaded: false,
    nodes: [], devices: [], stages: [], templates: [],
    // 🔴 2026-10-21（用户需求）：打印页左栏在项目树下方加「系统树」（系统分类树 + 其下挂模板）
    cats: [], catTpls: [],
    nodeId: null,
    catId: null,            // 系统树选中的分类（null = 不额外过滤；= 台账页口径「再点一次取消」）
    catTplId: null,         // 系统树里选中的模板（null = 不按模板过滤）
    devSel: new Set(),
    stageSel: new Set(),
    mode: 'report',          // report | record
    merge: 'single',         // single | book | matrix
    lastMerge: 'single',
    tpl: 'classic',          // classic | wide | minimal
    fields: new Set(['project', 'location', 'performer', 'sign', 'qr', 'page', 'segment']),
    // 打印范围（§7.6 要点 8 / 12）：current = 主入口（设备 × 阶段，只出当前件）；
    // segments = 独立入口（换下件凭证，按装配段出）。段集非空即视为「按段打印」。
    scope: 'current',
    segSel: new Set(),
    includeVoid: false,      // 含作废设备（后端默认过滤，不给开关就会「静默不打」）
    stageInit: false,        // 阶段默认勾选只在首次/换项目时做，之后允许用户全部取消
    warnings: [],
    signs: [
      { kind: '建设单位', name: '' },
      { kind: '监理单位', name: '' },
      { kind: '施工单位', name: '' },
    ],
    extras: [],
    payload: null,
    lastHtml: '',
    zoom: 0.82,
    busy: false,
    treeOpen: new Set(),
    treeFold: new Set(),
    catTreeOpen: new Set(),   // 系统树展开的分类 id
    catTplOpen: new Set(),    // 系统树展开的模板 id
  };

  const SIGN_KINDS = ['建设单位', '监理单位', '施工单位', '设计单位', '调试单位', '使用单位', '其他'];

  // ---------------------------------------------------------------- 小工具
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, c => (
      { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
    ));
  }
  function pad2(n) { return String(n).padStart(2, '0'); }
  function dayOf(s) { return String(s || '').slice(0, 10).replace(/-/g, '.'); }
  function dtMin(s) { return global.fmtDt(s); }
  function chunk(arr, n) {
    const out = [];
    for (let i = 0; i < arr.length; i += n) out.push(arr.slice(i, i + n));
    return out.length ? out : [[]];
  }
  function canReport() { return hasPerm(RP) || isAdminUser(); }
  function devById(id) { return S.devices.find(d => d.id === id) || null; }
  function nodeById(id) { return S.nodes.find(n => n.id === id) || null; }
  function rootNameOf(devId) {
    const d = devById(devId);
    if (!d) return '';
    const n = nodeById(d.project_root_id);
    return n ? n.name : '';
  }
  function projName() {
    for (const id of S.devSel) {
      const n = rootNameOf(id);
      if (n) return n;
    }
    return '';
  }
  function extrasOn() {
    return S.extras.filter(e => e.on && String(e.label || '').trim() && String(e.value || '').trim());
  }

  // ---------------------------------------------------------------- 数据
  async function loadOptions() {
    const j = await api('/commissioning/print/options');
    S.nodes = j.nodes || [];
    S.devices = j.devices || [];
    S.stages = j.stages || [];
    S.templates = j.templates || [];
    // 🔴 2026-10-21：系统树数据（系统分类树 + 其下挂载的调试模板）
    S.cats = j.categories || [];
    S.catTpls = j.cat_templates || [];
    // 默认展开根与一级
    if (!S.treeOpen.size) {
      const roots = S.nodes.filter(n => n.parent_id == null);
      roots.forEach(r => S.treeOpen.add(r.id));
      S.nodes.filter(n => roots.some(r => r.id === n.parent_id)).forEach(n => S.treeOpen.add(n.id));
    }
    // 只保留仍然存在的选择（台账里删了/作废了不会留脏 id）
    const avail = new Set(S.devices.map(d => d.id));
    [...S.devSel].forEach(id => { if (!avail.has(id)) S.devSel.delete(id); });
    // 首次进入自动勾选当前范围的前 6 台（有记录的优先），避免空白页
    if (!S.devSel.size) {
      const pool = S.devices.filter(d => !d.is_void).sort((a, b) => (b.record_count || 0) - (a.record_count || 0));
      pool.slice(0, 6).forEach(d => S.devSel.add(d.id));
    }
    const first = !S.stageInit;
    sanitizeStages(first);
    S.stageInit = true;
    // 🔴 只读用户必须默认落在「调试记录」：报告要 commissioning:report，
    //    若沿用默认 report，进页第一屏就是 403 + 空白（2026-10-20 实测）。
    if (!canReport() && S.mode === 'report') { S.mode = 'record'; S.merge = 'single'; }
    S.loaded = true;
  }

  /** 阶段集合必须与「已选设备所属项目」一致。
   *  `autofill` 只在**首次进入 / 切换项目节点**时为 true —— 否则用户取消最后一个阶段后
   *  会被立刻补选回来（2026-10-20 实测的「阶段无法清空」）。
   */
  function sanitizeStages(autofill) {
    const roots = new Set();
    S.devSel.forEach(id => { const d = devById(id); if (d) roots.add(d.project_root_id); });
    [...S.stageSel].forEach(id => {
      const s = S.stages.find(x => x.id === id);
      if (!s || (roots.size && !roots.has(s.project_id))) S.stageSel.delete(id);
    });
    if (!S.stageSel.size && autofill) {
      S.stages.filter(s => s.is_active && (!roots.size || roots.has(s.project_id)))
        .slice(0, 10).forEach(s => S.stageSel.add(s.id));
    }
  }

  let _reqSeq = 0;        // 取数序号：慢网下后发先至的旧响应必须丢弃，否则预览会“回退”
  let _reloadTimer = 0;   // 连续点击合并：来回勾选/切节点只认最后一次，避免请求风暴

  /** 预览区「取数中」角标 —— 点击后**立即**给出反馈。
   *  ⚠️ 2026-10-21 用户实测「迟钝、像点了没反应」：旧实现点击后要等整个
   *  POST /payload 回来才重渲预览，期间界面毫无变化 ⇒ 感知上就是卡死/无响应。 */
  function showBusy(on) {
    const p = document.getElementById('cp_preview');
    if (p) p.classList.toggle('loading', !!on);
  }

  /** 合并 150ms 内的连续取数请求（同步重绘不受影响，照旧立即执行）。 */
  function scheduleReload() {
    showBusy(true);
    clearTimeout(_reloadTimer);
    _reloadTimer = setTimeout(() => { _reloadTimer = 0; reloadPayload(); }, 150);
  }

  /** 当前是否「按装配段打印」（独立入口：换下件凭证）。
   *  一段一页、不跨段合并 —— 段集非空即成立（`S.scope` 由 `openSegments` 置位）。 */
  function segMode() { return S.scope === 'segments' && S.segSel.size > 0; }

  async function reloadPayload() {
    clearTimeout(_reloadTimer); _reloadTimer = 0;
    sanitizeStages(false);
    if (!segMode() && (!S.devSel.size || !S.stageSel.size)) {
      _reqSeq++;
      S.payload = null; S.warnings = [];
      showBusy(false);
      renderPreview(); return;
    }
    const seq = ++_reqSeq;
    S.busy = true;
    showBusy(true);
    try {
      // 两个入口**同一个端点、同一套渲染**（§7.6 要点 8）：只换范围参数，不写第二套。
      // ⚠️ 按段出时**不传** device_ids / stage_ids —— 后端按段所在项目解析阶段，
      //    传了反而是 422（两套同时给 = 不静默取舍，要点 12）。
      const body = segMode()
        ? { mode: S.mode, merge: 'single', scope: 'segments', segment_ids: [...S.segSel] }
        : {
          mode: S.mode,
          merge: S.mode === 'record' ? 'single' : S.merge,
          device_ids: [...S.devSel],
          stage_ids: [...S.stageSel],
          include_void: S.includeVoid,
        };
      // F3-02：先校验序号再落 S.payload（此前先赋值 → 旧响应晚到会覆盖新请求的载荷）
      const p = await api('/commissioning/print/payload', {
        method: 'POST',
        body: JSON.stringify(body),
      });
      if (seq !== _reqSeq) return;           // 已被更新的请求取代
      S.payload = p;
      S.warnings = (S.payload && S.payload.warnings) || [];
    } catch (e) {
      if (seq !== _reqSeq) return;
      S.payload = null; S.warnings = [];
      toast('取数失败：' + ((e && e.message) || e));
    } finally {
      if (seq === _reqSeq) { S.busy = false; showBusy(false); renderPreview(); }
    }
  }

  // ---------------------------------------------------------------- 主渲染
  function render() {
    const main = document.getElementById('cs_main');
    if (!main) return;
    main.innerHTML = shellHtml();
    if (!S.loaded) {
      const placeholder = main.querySelector('.cp-main');
      placeholder.innerHTML = '<div class="cp-empty">正在加载打印数据…</div>';
      loadOptions()
        .then(() => {
          // F3-03：首载竞态 —— 加载期间已切走（页签被重绘 ⇒ 占位节点脱离）则不得回写 shell
          if (!placeholder.isConnected || !main.contains(placeholder)) return;
          main.innerHTML = shellHtml(); paint(); reloadPayload();
        })
        .catch(e => {
          if (!placeholder.isConnected || !main.contains(placeholder)) return;
          placeholder.innerHTML = '<div class="cp-empty">加载失败：' + esc((e && e.message) || e) + '</div>';
        });
      return;
    }
    paint();
    reloadPayload();
    // 🔴 每次进页都刷新选项：台账里新建设备/阶段/模板后，若不刷新，打印页永远看不到
    //    （2026-10-20 审查发现的「必须整页刷新」）。
    loadOptions()
      .then(() => {
        if (!document.getElementById('cp_tree')) return;   // 已切走
        paint(); reloadPayload();
      })
      .catch(() => { /* 选项刷新失败不打断已有预览，下次进页重试 */ });
  }

  function shellHtml() {
    return '' +
      '<div class="cp-wrap' + (S.scope === 'segments' ? ' cp-wrap-seg' : '') + '">' +
        // 按段打印（独立入口）：一件实物 × 一个阶段，范围由调用方给定 ⇒ 左侧选择器无意义
        '<aside class="cp-side' + (S.scope === 'segments' ? ' hidden' : '') + '">' +
          '<div class="cp-sec"><div class="cp-sech">项目树</div><div class="cp-tree cp-tree-fix" id="cp_tree"></div></div>' +
          // 🔴 2026-10-21（用户需求）：项目树下方加「系统树」——
          //    口径与调试台账页**完全一致**（点分类名 = 按该分类筛设备），其下挂载调试模板。
          '<div class="cp-sec"><div class="cp-sech">系统树</div><div class="cp-tree cp-tree-fix" id="cp_cattree"></div>' +
            '<div class="cp-note">点分类名 = 按该分类（含子级）筛设备；点模板名 = 按该模板筛设备。</div></div>' +
          '<div class="cp-sec"><div class="cp-sech">设备 <span id="cp_devcnt"></span></div>' +
            '<label class="cp-row"><input type="checkbox" id="cp_void" data-act="CPrint.toggleVoid" data-ev="change" data-args="[&quot;$el&quot;]">' +
              '<span>含作废设备</span></label>' +
            '<div class="cp-devs" id="cp_devs"></div></div>' +
        '</aside>' +
        '<div class="cp-main">' +
          '<div class="cp-bar">' +
            (S.scope === 'segments'
              ? '<button class="sm ghost" data-act="CPrint.exitSegments">← 按设备打印</button>' +
                '<span class="cp-note" id="cp_seginfo"></span>'
              : '') +
            '<div class="cp-seg cols-2" id="cp_mode">' +
              '<button data-act="CPrint.setMode" data-args="[&quot;report&quot;]">调试报告</button>' +
              '<button data-act="CPrint.setMode" data-args="[&quot;record&quot;]">调试记录</button>' +
            '</div>' +
            '<span class="sp"></span>' +
            '<button class="sm ghost" data-act="CPrint.zoomOut">−</button>' +
            '<span class="cp-zoomv" id="cp_zoomv"></span>' +
            '<button class="sm ghost" data-act="CPrint.zoomIn">＋</button>' +
            '<button class="sm" data-act="CPrint.doPrint">打印 / 导出 PDF</button>' +
          '</div>' +
          '<div class="cp-warn hidden" id="cp_warn"></div>' +
          '<div class="cp-preview" id="cp_preview"><div class="cp-zoom" id="cp_zoom"><div class="cp-stack" id="cp_stack"></div></div></div>' +
        '</div>' +
        '<aside class="cp-panel">' +
          (S.scope === 'segments' ? '' :
            '<div class="cp-sec"><div class="cp-sech">调试阶段</div><div id="cp_stages"></div></div>') +
          (S.scope === 'segments' ? '' :
            '<div class="cp-sec" id="cp_merge_sec"><div class="cp-sech">报告结构</div>' +
            '<div class="cp-seg cols-3" id="cp_merge">' +
              '<button data-act="CPrint.setMerge" data-args="[&quot;single&quot;]">逐台</button>' +
              '<button data-act="CPrint.setMerge" data-args="[&quot;book&quot;]">合订</button>' +
              '<button data-act="CPrint.setMerge" data-args="[&quot;matrix&quot;]">矩阵</button>' +
            '</div>' +
            '<div class="cp-note cp-note-fix" id="cp_mergehint"></div>' +
          '</div>') +
          '<div class="cp-sec"><div class="cp-sech">版式</div>' +
            '<div class="cp-seg cols-3" id="cp_tpl">' +
              '<button data-act="CPrint.setTpl" data-args="[&quot;classic&quot;]">经典表单</button>' +
              '<button data-act="CPrint.setTpl" data-args="[&quot;wide&quot;]">工程台账</button>' +
              '<button data-act="CPrint.setTpl" data-args="[&quot;minimal&quot;]">简约三线</button>' +
            '</div>' +
            '<div class="cp-note" id="cp_tplhint"></div></div>' +
          '<div class="cp-sec"><div class="cp-sech">字段</div><div id="cp_fields"></div></div>' +
          '<div class="cp-sec"><div class="cp-sech">签署单位</div><div id="cp_signs"></div>' +
            '<button class="sm ghost cp-add" data-act="CPrint.addSign">＋ 添加签署单位</button>' +
            '<div class="cp-note">列表顺序 = 签字栏从左到右的顺序。</div></div>' +
          '<div class="cp-sec"><div class="cp-sech">补充信息</div><div id="cp_extras"></div>' +
            '<button class="sm ghost cp-add" data-act="CPrint.addExtra">＋ 添加一项</button>' +
            '<div class="cp-note">调试模块里没有的字段（合同编号、建设单位、环境条件…）在这里填。</div></div>' +
        '</aside>' +
      '</div>';
  }

  function paint() {
    const info = document.getElementById('cp_seginfo');
    if (info) {
      info.textContent = '按装配段打印：' + S.segSel.size +
        ' 段（一段一页，结论按该段自己的记录复算）';
    }
    paintTree();
    paintCatTree();
    paintDevs();
    paintStages();
    paintPanel();
  }

  // ---------------------------------------------------------------- 左栏
  function paintTree() {
    const box = document.getElementById('cp_tree');
    if (!box) return;
    const kids = {};
    S.nodes.forEach(n => { (kids[n.parent_id] = kids[n.parent_id] || []).push(n.id); });
    const devCnt = {};
    S.devices.forEach(d => { devCnt[d.project_node_id] = (devCnt[d.project_node_id] || 0) + 1; });
    // 🔴 2026-10-21（用户实测「选不了根」）：徽标必须显示**子树设备总数**。
    //    旧写法只数直接挂在节点上的设备 ⇒ 根/分支节点一律显示 0（不显示），
    //    看着像空的、点上去也没动静——用户于是以为「只能选叶子」。
    const subCnt = {};
    function count(id) {
      if (subCnt[id] != null) return subCnt[id];      // 已算过 ⇒ 防环/多父重复累加
      let n = devCnt[id] || 0;
      (kids[id] || []).forEach(c => { n += count(c); });
      subCnt[id] = n;
      return n;
    }
    // ⚠️ 兜底全节点：parent_id 指向已删节点的孤儿分支不在 root 链上，
    //    只从 root 起算会让这类节点的徽标恒为 0（⇒ 又变回「像选不了」）。
    S.nodes.forEach(n => count(n.id));

    function treeHtml(pid, lvl) {
      return (kids[pid] || []).map(id => {
        const n = nodeById(id);
        if (!n) return '';
        const has = (kids[id] || []).length > 0;
        const open = S.treeOpen.has(id);
        const cnt = subCnt[id] || 0;
        // 🔴 整行可点（pickNode 上移到行容器）：旧实现只有姓名那一小条 <50px 可点，
        //    点行的空白处毫无反应——「点了没反应」的另一来源。折叠三角带 data-stop，
        //    命中三角时中断链，不会再顺带触发 pickNode。
        let h = '<div class="cp-tnode' + (open ? ' open' : '') + (S.nodeId === id ? ' on' : '') +
          '" data-lvl="' + Math.min(lvl, 6) + '" data-node="' + id + '"' +
          ' data-act="CPrint.pickNode" data-args="' + escA(JSON.stringify([id])) + '">' +
          '<span class="car" data-stop data-act="CPrint.toggleFold" data-args="' + escA(JSON.stringify([id])) + '">' + (has ? '▶' : '·') + '</span>' +
          '<span class="nm">' + esc(n.name) + '</span>' +
          (cnt ? '<span class="cnt">' + cnt + '</span>' : '') +
          '</div>';
        if (has && open) h += treeHtml(id, lvl + 1);
        return h;
      }).join('');
    }
    // 树行落容器一律走 Tree.rowsInto（= innerHTML + applyIndent，原子操作）
    Tree.rowsInto(box, treeHtml(null, 1) || '<div class="cp-note">暂无项目节点</div>');
  }

  function paintDevs() {
    const box = document.getElementById('cp_devs');
    const cnt = document.getElementById('cp_devcnt');
    if (!box) return;
    const ds = scopedDevices();
    if (cnt) cnt.textContent = '已选 ' + S.devSel.size;
    if (!ds.length) {
      box.innerHTML = '<div class="cp-note">该节点下暂无设备</div>';
      return;
    }
    box.innerHTML = ds.map(d => {
      const on = S.devSel.has(d.id);
      return '<label class="cp-dev' + (on ? ' on' : '') + '">' +
        '<input type="checkbox" name="cp_device" aria-label="选择设备" data-act="CPrint.toggleDev" data-ev="change" data-args="' + escA(JSON.stringify([d.id, '$el'])) + '"' +
          (on ? ' checked' : '') + '>' +
        '<span class="sp"><span class="nm"><b>' + esc(d.code) + '</b> · ' + esc(d.name || '') + '</span>' +
        '<span class="mt"><span class="pill">' + esc(d.template_name || '手工建档') + '</span>' +
        '<span class="pill">' + (d.item_count || 0) + ' 项</span>' +
        '<span class="pill">' + (d.record_count || 0) + ' 轮</span>' +
        (d.is_void ? '<span class="pill bad">已作废</span>' : '') +
        '</span></span></label>';
    }).join('');
  }

  // ---------------------------------------------------------------- 系统树
  /** 系统树：分类树（每项目一棵）+ 其下挂载的调试模板。
   *  口径与调试台账页**完全一致**：点分类名 = 按该分类（含子级）筛设备。
   *  用户明确要求「系统树下挂模板」⇒ 模板作为分类的子行呈现。
   */
  function catById(id) { return S.cats.find(c => c.id === id) || null; }

  /** 分类子树 id 集合（含自身）。 */
  function catSubtreeIds(rootId) {
    const kids = {};
    S.cats.forEach(c => { (kids[c.parent_id] = kids[c.parent_id] || []).push(c.id); });
    const out = new Set();
    const stack = [rootId];
    while (stack.length) {
      const x = stack.pop();
      if (out.has(x)) continue;
      out.add(x);
      (kids[x] || []).forEach(c => stack.push(c));
    }
    return out;
  }

  /** 当前两棵树共同筛出的设备集合（项目树 ∩ 系统树）。
   *  - 项目树：选中的节点子树；
   *  - 系统树：选中的分类子树（catId）或模板（catTplId）。
   */
  function scopedDevices() {
    let ds = S.devices;
    if (S.nodeId) {
      const scope = subtreeIds(S.nodeId);
      ds = ds.filter(d => scope.has(d.project_node_id));
    }
    if (S.catTplId != null) {
      ds = ds.filter(d => d.template_id === S.catTplId);
    } else if (S.catId != null) {
      const cs = catSubtreeIds(S.catId);
      ds = ds.filter(d => d.category_id != null && cs.has(d.category_id));
    }
    return ds;
  }

  function paintCatTree() {
    const box = document.getElementById('cp_cattree');
    if (!box) return;
    if (!S.cats.length) {
      box.innerHTML = '<div class="cp-note">暂无系统分类</div>';
      return;
    }
    // ⚠️ 此处刻意**不用** `Object.groupBy`：它要求 Chromium 117 / Firefox 119 / **Safari 17.4**，
    //    为省两行把整体基线抬高约两年不划算（见 docs/BROWSER_BASELINE.md 禁用清单）。
    //    手写累加循环是基线内完全等价的写法，**不要再"顺手现代化"**。
    const tplOf = {};
    S.catTpls.forEach(t => { (tplOf[t.category_id] = tplOf[t.category_id] || []).push(t); });
    const projName = {};
    S.nodes.forEach(n => { if (n.parent_id == null) projName[n.id] = n.name; });

    /** 某项目内的分类子树行（根 = parent_id 为 null 的分类，**根也可点选**）。 */
    function catHtmlOf(projectId, pid, lvl) {
      const kids = S.cats.filter(c => c.project_id === projectId && c.parent_id === pid);
      return kids.map(c => {
        const hasKids = S.cats.some(x => x.project_id === projectId && x.parent_id === c.id);
        const tpls = tplOf[c.id] || [];
        const open = S.catTreeOpen.has(c.id);
        const cnt = c.subtree_device_count || 0;
        // 分类行：整行可点（点分类名 = 按该分类含子级筛设备，再点一次取消）
        let h = '<div class="cp-tnode' + (open ? ' open' : '') + (S.catId === c.id ? ' on' : '') +
          '" data-lvl="' + Math.min(lvl, 6) + '" data-node="' + c.id + '"' +
          ' data-act="CPrint.pickCat" data-args="' + escA(JSON.stringify([c.id])) + '">' +
          '<span class="car" data-stop data-act="CPrint.toggleCatFold" data-args="' + escA(JSON.stringify([c.id])) + '">' +
          ((hasKids || tpls.length) ? '▶' : '·') + '</span>' +
          '<span class="nm">' + esc(c.name) + '</span>' +
          (cnt ? '<span class="cnt">' + cnt + '</span>' : '') +
          '</div>';
        if (open) {
          if (hasKids) h += catHtmlOf(projectId, c.id, lvl + 1);
          // 模板行：挂在所属分类下（点模板名 = 按该模板筛设备）
          if (tpls.length) {
            h += tpls.map(t =>
              // 🔴 模板行用独立的 data-tpl（不用 data-node）—— 分类 id 与模板 id 是**两套 id 空间**，
              //    共用 data-node 会让选择器/事件在 id 撞号时歧义。
              '<div class="cp-tnode cp-tnode-tpl' + (S.catTplId === t.id ? ' on' : '') +
              '" data-lvl="' + Math.min(lvl + 1, 6) + '" data-tpl="' + t.id + '"' +
              ' data-act="CPrint.pickCatTpl" data-args="' + escA(JSON.stringify([t.id])) + '">' +
              '<span class="car">·</span>' +
              '<span class="nm">' + esc(t.name) + '</span>' +
              (t.device_count ? '<span class="cnt">' + t.device_count + '</span>' : '') +
              '</div>').join('');
          }
        }
        return h;
      }).join('');
    }

    // 顶级 = 各项目的分类树（分类按 project_id 归属项目）
    let h = '';
    const projIds = [];
    S.cats.forEach(c => { if (projIds.indexOf(c.project_id) < 0) projIds.push(c.project_id); });
    projIds.forEach(pid => {
      const label = projName[pid] || ('项目 ' + pid);
      // 项目分组行 = 「全部系统」（等价不额外过滤），可点以取消分类筛选
      h += '<div class="cp-tnode cp-cats-grp' + (S.catId == null && S.catTplId == null ? ' on' : '') +
        '" data-lvl="1" data-grp="' + pid + '"' +
        ' data-act="CPrint.pickCat" data-args="' + escA(JSON.stringify([0])) + '">' +
        '<span class="car">·</span><span class="nm">' + esc(label) + '</span>' +
        '<span class="cnt">全部</span></div>';
      h += catHtmlOf(pid, null, 2);
    });
    Tree.rowsInto(box, h || '<div class="cp-note">暂无系统分类</div>');
  }

  function toggleCatFold(id, ev) {
    if (ev && ev.stopPropagation) ev.stopPropagation();
    if (S.catTreeOpen.has(id)) S.catTreeOpen.delete(id); else S.catTreeOpen.add(id);
    paintCatTree();
  }

  function subtreeIds(rootId) {
    const kids = {};
    S.nodes.forEach(n => { (kids[n.parent_id] = kids[n.parent_id] || []).push(n.id); });
    const out = new Set();
    const stack = [rootId];
    while (stack.length) {
      const x = stack.pop();
      if (out.has(x)) continue;
      out.add(x);
      (kids[x] || []).forEach(c => stack.push(c));
    }
    return out;
  }

  function paintStages() {
    const box = document.getElementById('cp_stages');
    if (!box) return;
    // 只列「选中设备所属项目」的阶段：跨项目混选时按并集
    const roots = new Set();
    S.devSel.forEach(id => {
      const d = devById(id);
      if (d) roots.add(d.project_root_id);
    });
    const list = S.stages.filter(s => !roots.size || roots.has(s.project_id));
    if (!list.length) {
      box.innerHTML = '<div class="cp-note">所选设备暂无调试阶段</div>';
      return;
    }
    box.innerHTML = list.map(s => {
      const on = S.stageSel.has(s.id);
      const n = S.devices.filter(d => S.devSel.has(d.id) &&
        d.project_root_id === s.project_id).length;
      return '<label class="cp-row"><input type="checkbox" name="cp_stage" aria-label="选择调试阶段" data-act="CPrint.toggleStage" data-ev="change" ' +
        'data-args="' + escA(JSON.stringify([s.id, '$el'])) + '"' + (on ? ' checked' : '') + '>' +
        '<span>' + esc(s.name) + '</span>' +
        '<span class="hint">' + (s.is_active ? (n ? n + ' 台' : '—') : '已停用') + '</span></label>';
    }).join('');
  }

  // ---------------------------------------------------------------- 右栏
  function paintPanel() {
    const modeBox = document.getElementById('cp_mode');
    if (modeBox) {
      [...modeBox.querySelectorAll('button')].forEach(b => {
        const m = b.getAttribute('data-args').indexOf('record') >= 0 ? 'record' : 'report';
        b.classList.toggle('on', S.mode === m);
        if (m === 'report' && !canReport()) {
          b.disabled = true;
          b.title = '需要 commissioning:report 权限';
        }
      });
    }
    const mergeBox = document.getElementById('cp_merge');
    if (mergeBox) {
      [...mergeBox.querySelectorAll('button')].forEach(b => {
        const v = b.getAttribute('data-args');
        const key = v.indexOf('book') >= 0 ? 'book' : v.indexOf('matrix') >= 0 ? 'matrix' : 'single';
        b.classList.toggle('on', S.merge === key);
      });
      const sec = document.getElementById('cp_merge_sec');
      if (sec) sec.classList.toggle('hidden', S.mode === 'record');
    }
    const hint = document.getElementById('cp_mergehint');
    if (hint) {
      hint.textContent = S.merge === 'matrix'
        ? '每张表 = 同一模板 × 同一阶段 × 最多 6 台设备；设备多或调试项多都会自动续页。'
        : S.merge === 'book'
        ? '同一模板生成的设备合订为一册（封面 + 摘要 + 逐台明细）。'
        : '每台设备独立成册，适合分发给不同责任人签认。';
    }
    const tplBox = document.getElementById('cp_tpl');
    if (tplBox) {
      [...tplBox.querySelectorAll('button')].forEach(b => {
        const k = b.getAttribute('data-args');
        const key = k.indexOf('minimal') >= 0 ? 'minimal' : k.indexOf('wide') >= 0 ? 'wide' : 'classic';
        b.classList.toggle('on', S.tpl === key);
        // 合订册 = 纵向封面/摘要 + 明细；一份文档只能一个 @page 方向 ⇒ 横向台账不可合订
        const off = (key === 'wide' && S.merge === 'book' && S.mode === 'report');
        b.disabled = off;
        b.title = off ? '横向页不能与纵向封面合订，请改用「逐台」或「矩阵」' : '';
      });
      const th = document.getElementById('cp_tplhint');
      if (th) {
        th.textContent = (S.tpl === 'wide' && S.merge === 'book' && S.mode === 'report')
          ? '工程台账为 A4 横向，无法与纵向封面合订。'
          : S.tpl === 'wide' ? 'A4 横向宽表，适合现场使用。' : '';
      }
    }
    paintFields();
    paintSigns();
    paintExtras();
    const v = document.getElementById('cp_void');
    if (v) v.checked = S.includeVoid;
  }

  /** 字段开关：按当前版式过滤（模板里没位置的置灰并注明，杜绝死开关）。 */
  function paintFields() {
    const box = document.getElementById('cp_fields');
    if (!box) return;
    const active = (S.mode === 'report' && S.merge === 'matrix') ? 'matrix' : S.tpl;
    const allow = TPL_FIELDS[active] || [];
    box.innerHTML = FIELD_DEFS.map(([k, label]) => {
      const ok = allow.indexOf(k) >= 0;
      return '<label class="cp-row' + (ok ? '' : ' off') + '">' +
        '<input type="checkbox" name="cp_field" aria-label="打印字段" data-act="CPrint.toggleField" data-ev="change" data-args="' + escA(JSON.stringify([k, '$el'])) + '"' +
        (S.fields.has(k) ? ' checked' : '') + (ok ? '' : ' disabled') + '>' +
        '<span>' + label + '</span>' +
        (ok ? '' : '<span class="hint">模板未用</span>') + '</label>';
    }).join('');
  }

  function paintSigns() {
    const box = document.getElementById('cp_signs');
    if (!box) return;
    if (!S.signs.length) { box.innerHTML = '<div class="cp-note">未配置，签字栏不显示</div>'; return; }
    box.innerHTML = S.signs.map((s, i) =>
      '<div class="cp-srow">' +
        '<select name="cp_sign_kind" aria-label="签署单位类型" data-act="CPrint.setSignKind" data-ev="change" data-args="' + escA(JSON.stringify([i, '$value'])) + '">' +
          SIGN_KINDS.map(k => '<option' + (k === s.kind ? ' selected' : '') + '>' + k + '</option>').join('') +
        '</select>' +
        '<input type="text" name="cp_sign_name" aria-label="签署单位名称" value="' + esc(s.name) + '" placeholder="单位名称" ' +
          'data-act="CPrint.setSignName" data-ev="input" data-args="' + escA(JSON.stringify([i, '$value'])) + '">' +
        '<span class="cp-ops">' +
          '<button data-act="CPrint.moveSign" data-args="' + escA(JSON.stringify([i, -1])) + '"' + (i === 0 ? ' disabled' : '') + '>↑</button>' +
          '<button data-act="CPrint.moveSign" data-args="' + escA(JSON.stringify([i, 1])) + '"' +
            (i === S.signs.length - 1 ? ' disabled' : '') + '>↓</button>' +
          '<button data-act="CPrint.delSign" data-args="' + escA(JSON.stringify([i])) + '">×</button>' +
        '</span>' +
      '</div>').join('');
  }

  function paintExtras() {
    const box = document.getElementById('cp_extras');
    if (!box) return;
    if (!S.extras.length) { box.innerHTML = '<div class="cp-note">未添加</div>'; return; }
    box.innerHTML = S.extras.map((e, i) =>
      '<div class="cp-ex">' +
        '<div class="top">' +
        '<input type="checkbox" data-act="CPrint.toggleExtra" data-ev="change" data-args="' + escA(JSON.stringify([i, '$el'])) + '"' +
            (e.on ? ' checked' : '') + '>' +
          '<input type="text" value="' + esc(e.label) + '" placeholder="名称，如 合同编号" ' +
            'data-act="CPrint.setExtraLabel" data-ev="input" data-args="' + escA(JSON.stringify([i, '$value'])) + '">' +
          '<button class="del" data-act="CPrint.delExtra" data-args="' + escA(JSON.stringify([i])) + '">×</button>' +
        '</div>' +
        '<input class="val" type="text" value="' + esc(e.value) + '" placeholder="值" ' +
          'data-act="CPrint.setExtraValue" data-ev="input" data-args="' + escA(JSON.stringify([i, '$value'])) + '">' +
      '</div>').join('');
  }

  // ---------------------------------------------------------------- 页面渲染
  function hasField(k) { return S.fields.has(k); }

  /** 实物信息（§7.6「纸张字段：实物码 / 物料 / 序列号」）—— 三套纵向版式共用一张表。
   *
   *  **实物码必印、不受任何开关影响**：凭证上少了它的实物码就等于没有凭证资格；
   *  物料编码·名称、出厂序列号跟随同一行（拆开只会造出「有码没型号」的怪凭证）。
   *  段起止时间与「第 N 件 / 共 M 件」跟随 `segment` 开关 —— 它们只是段的时间摘要。
   *  ⚠️ 无段设备（存量 / 外部）印「未绑定」不报错：存量零破坏（§7.6 表格末行）。 */
  function assetMeta(d) {
    const code = (d && d.asset_code) ? d.asset_code : '未绑定';
    const mat = (d && (d.asset_material_code || d.asset_material_name))
      ? [d.asset_material_code || '', d.asset_material_name || ''].filter(Boolean).join(' ')
      : '';
    const out = [['实物码', code]];
    if (mat) out.push(['物料', mat]);
    if (d && d.asset_vendor_serial) out.push(['出厂序列号', d.asset_vendor_serial]);
    if (hasField('segment') && d && d.segment_seq != null) {
      // 只有换装过的设备才标件序（未换装时「第 1 件 / 共 1 件」纯噪音，T34 同口径）
      if ((d.segment_total || 1) > 1) {
        out.push(['件序', '第 ' + d.segment_seq + ' 件 / 共 ' + d.segment_total + ' 件']);
      }
      if (d.segment_installed_at) out.push(['装入时间', dtMin(d.segment_installed_at)]);
      if (d.segment_removed_at) out.push(['换下时间', dtMin(d.segment_removed_at)]);
    }
    return out;
  }

  /** 「该件已换下」/「设备已作废」横幅 —— **不受字段开关影响**：它回答的是
   *  「你手上这张是第几件的凭证」，属于凭证身份而不是可摘的版式信息（§7.6 独立入口 / T29）。
   *
   *  ⚠️ 作废必须与换装分开（§5.3 第 5 行 / §7.6「与含作废设备的关系」）：设备作废也会
   *  关闭最后一段（`remove_reason` 由系统写「设备作废」），若照旧印「该件已换下」，
   *  签字人会以为这台机器换过件 —— 实际上机器整个不在册了。判据用系统写入的原因串，
   *  不给用户自由填写留歧义（人写的拆下原因里出现这四个字也不走这支，见下）。 */
  function segBanner(d) {
    if (!d || !d.segment_removed_at) return '';
    if (d.segment_removed_reason === '设备作废') {
      return '<div class="cp-sum"><b>设备已作废</b> ' +
        esc(dtMin(d.segment_removed_at)) + '　该件随之关闭</div>';
    }
    return '<div class="cp-sum"><b>该件已换下</b> ' + esc(dtMin(d.segment_removed_at)) +
      (d.segment_removed_reason ? '　原因：' + esc(d.segment_removed_reason) : '') + '</div>';
  }

  /** 凭证编号 = `设备编号-阶段码`，换装过的再加段后缀 `-S{seq}`（§7.6 要点 4）。
   *  ⚠️ 无段设备**保持原串**（不加 `-S` 空位）⇒ 存量打印件编号格式一字不变。 */
  function docNoOf(d, g) {
    const base = d.code + '-' + (g.stage_code || g.stage_id);
    return (d.segment_seq != null) ? base + '-S' + d.segment_seq : base;
  }

  /** 二维码串：`CP|单号|设备编号|S2|实物码|阶段`（§7.6 要点 4）。
   *  无段设备保持原串、不加空位 —— 老扫码枪/老解析器读到的是同一串。 */
  function qrText(docNo, dev, stageName, tail) {
    const seg = (dev && dev.segment_seq != null)
      ? '|S' + dev.segment_seq + '|' + (dev.asset_code || '') : '';
    return 'CP|' + docNo + '|' + dev.code + seg + '|' + stageName + (tail || '');
  }

  /** 报告编号精确到分钟：原实现只到日 ⇒ 同一天两份报告编号相同，签认件无法区分。 */
  function repNo() {
    const d = new Date();
    return 'CRP-' + d.getFullYear() + pad2(d.getMonth() + 1) + pad2(d.getDate()) +
      '-' + pad2(d.getHours()) + pad2(d.getMinutes());
  }

  /** 二维码：编码文档身份（报告号 | 设备 | 阶段 | 日期）。
   *  走已有的通用 `/api/qr`（segno 渲染），必须带 token（`up()`），否则 <img> 过不了鉴权。 */
  function qrBox(cls, text) {
    if (!hasField('qr') || !text) return '';
    const src = up('/api/qr?size=4&text=' + encodeURIComponent(text));
    return '<div class="cp-qr' + (cls ? ' ' + cls : '') + '">' +
      '<img src="' + esc(src) + '" alt="验真二维码"></div>';
  }

  function signBlock(extra) {
    if (!hasField('sign') || !S.signs.length) return '';
    const many = S.signs.length > 4 ? ' many' : '';
    const short = (extra || '').indexOf('compact') >= 0;
    return '<div class="cp-sign' + many + (extra ? ' ' + extra : '') + '">' +
      S.signs.map(s =>
        '<div class="s"><div class="k">' + esc(s.kind) + '</div>' +
        '<div class="u">' + esc(s.name || '\u3000') + '</div>' +
        '<div class="ln"></div>' +
        '<div class="d">' + (short ? '日期：____' : '日期：____ 年 __ 月 __ 日') + '</div></div>'
      ).join('') + '</div>';
  }

  function extrasLine() {
    const a = extrasOn();
    return a.length ? a.map(e => e.label + '：' + e.value).join('\u3000｜\u3000') : '';
  }

  function metaCell(k, v, w, mono) {
    return '<div class="m' + (w ? ' w' + w : '') + '"><div class="lb">' + esc(k) + '</div>' +
      '<div class="vl' + (mono ? ' mono' : '') + '">' + esc(v || '—') + '</div></div>';
  }

  function tableHtml(o) {
    // o: {rows, withStd, withDate, cls, bare, page}
    const std = o.withStd;
    const cls = 'cp-tbl' + (std ? '' : ' no-std') + (o.bare ? ' bare' : '') + (o.cls ? ' ' + o.cls : '');
    const head = '<thead><tr>' +
      '<th class="c c-no">序号</th><th class="c-name">调试项目</th>' +
      (std ? '<th class="c-std">标准要求</th>' : '') +
      '<th class="c-data">实测数据</th><th class="c c-res">结果</th>' +
      (o.withDate ? '<th class="c c-date">日期</th>' : '') +
      '<th>备注</th></tr></thead>';
    const body = '<tbody>' + o.rows.map(r => {
      const pass = r.result === 'passed';
      return '<tr><td class="c num">' + pad2(r.item_no) + '</td>' +
        '<td class="item">' + esc(r.item_name) + '</td>' +
        (std ? '<td>' + esc(r.standard || '') + '</td>' : '') +
        '<td class="data">' + esc(r.test_data || '—') + '</td>' +
        '<td class="res ' + (pass ? 'p' : 'f') + '">' +
          (o.bare ? (pass ? '通过' : '未过') : '<span class="g">' + (pass ? '✓' : '✗') + '</span>' + (pass ? '通过' : '未过')) +
        '</td>' +
        (o.withDate ? '<td class="c data">' + esc(dayOf(r.performed_at)) + '</td>' : '') +
        '<td>' + esc(r.note || '') + '</td></tr>';
    }).join('') + '</tbody>';
    return '<table class="' + cls + '">' + head + body + '</table>';
  }

  function foot(p, total, label, docNo) {
    if (!hasField('page')) return '';
    return '<div class="cp-foot"><span>' + esc(docNo || '') + ' · ' + esc(label) + '</span>' +
      '<span class="pn">第 <b>' + p + '</b> / ' + total + ' 页</span></div>';
  }

  /** 信息网格补空格：末行不足 4 列时补空单元格，否则边框会断在中间。 */
  function gridPad(html, used) {
    const pad = (4 - (used % 4)) % 4;
    return html + new Array(pad).fill(
      '<div class="m"><div class="lb">&nbsp;</div><div class="vl">&nbsp;</div></div>').join('');
  }

  // 经典表单（纵向）
  function pageClassic(o) {
    const d = o.dev;
    const std = (o.rows[0] || {}).standard != null;
    const title = o.kind === 'record' ? '调试记录' : '调试报告';
    let used = 4;
    let cells =
      metaCell('设备名称', d.name, 1) + metaCell('设备编号', d.code, 1, true) +
      metaCell('规格型号', d.model, 1) + metaCell('调试阶段', o.stageName, 1);
    if (hasField('location')) { cells += metaCell('安装位置', d.install_location, 2); used += 2; }
    cells += metaCell('设备分类', d.category_name, 1); used += 1;
    assetMeta(d).forEach(x => { cells += metaCell(x[0], x[1], 1, x[0] === '实物码'); used += 1; });
    if (hasField('performer')) { cells += metaCell('调试人员', o.performer, 1); used += 1; }
    cells += metaCell('来源模板', d.template_name, 1); used += 1;
    const meta = '<div class="cp-meta">' + gridPad(cells, used) + '</div>';

    const ex = extrasOn();
    const exBlock = ex.length
      ? '<div class="cp-meta cp-meta-ex">' +
        gridPad(ex.map(e => metaCell(e.label, e.value, 1)).join(''), ex.length) + '</div>'
      : '';
    const round = o.round
      ? '<div class="cp-round"><b>第 ' + o.round.no + ' 轮</b>' +
        '<span class="k">/ 共 ' + o.round.total + ' 轮</span>' +
        '<span class="cp-tag ' + (o.round.result === 'passed' ? 'p' : 'f') + '">' +
        (o.round.result === 'passed' ? '✓ 通过' : '✗ 未通过') + '</span>' +
        '<span class="sp"></span><span class="k">记录编号</span> ' + esc(o.round.record_no) +
        '<span class="k">时间</span> ' + esc(dtMin(o.round.at)) + '</div>'
      : '';
    const sum = o.round && o.round.summary
      ? '<div class="cp-sum"><b>本轮总结</b> ' + esc(o.round.summary) + '</div>' : '';
    const verdict = o.kind === 'report'
      ? '<div class="cp-verdict"><div class="l">调试结论</div><div class="v">' +
        '本阶段纳入 ' + (o.total || o.rows.length) + ' 项调试内容，均已取得通过记录，实测数据满足设计要求。' +
        '<br>结论：<b>合 格</b></div></div>'
      : '';
    const qr = qrBox('', qrText(o.docNo, d, o.stageName, '|' + dayOf(global.todayStr())));
    return '<div class="cp-page"><div class="cp-body">' +
      '<div class="cp-cl-head"><div class="cp-cl-logo"><div class="cp-cl-mark">R</div>' +
        '<div class="cp-cl-co"><b>设备调试</b><span>COMMISSIONING</span></div></div>' +
        '<div class="cp-cl-doc">文档编号 <b>' + esc(o.docNo) + '</b><br>打印日期 <b>' + dayOf(global.todayStr()) + '</b>' +
          qr + '</div></div>' +
      '<div class="cp-title">' + title + '</div>' +
      '<div class="cp-sub">' + (o.kind === 'record' ? 'COMMISSIONING RECORD' : 'COMMISSIONING REPORT') + '</div>' +
      (hasField('project') && o.projectName ? '<div class="cp-proj"><span>项目名称</span><b>' + esc(o.projectName) + '</b></div>' : '') +
      meta + exBlock + segBanner(d) + round + sum +
      tableHtml({ rows: o.rows, withStd: std, withDate: o.kind === 'report', bare: false }) +
      verdict + signBlock() +
      '</div>' + foot(o.page, o.pages, title, o.docNo) + '</div>';
  }

  // 简约三线表（纵向）
  function pageMinimal(o) {
    const d = o.dev;
    const std = (o.rows[0] || {}).standard != null;
    const title = o.kind === 'record' ? '调试记录' : '调试报告';
    const ex = extrasOn();
    const meta = [['设备编号', d.code], ['设备名称', d.name], ['规格型号', d.model],
      ['调试阶段', o.stageName]];
    if (hasField('location')) meta.push(['安装位置', d.install_location]);
    meta.push(['来源模板', d.template_name]);
    if (hasField('performer')) meta.push(['调试人员', o.performer]);
    assetMeta(d).forEach(x => meta.push(x));
    ex.forEach(e => meta.push([e.label, e.value]));
    const round = o.round
      ? '<div class="cp-sum"><b>第 ' + o.round.no + ' 轮 / 共 ' + o.round.total + ' 轮</b> ' +
        esc(o.round.record_no) + '　' + esc(dtMin(o.round.at)) +
        '　<b class="' + (o.round.result === 'passed' ? 'res p' : 'res f') + '">' +
        (o.round.result === 'passed' ? '✓ 通过' : '✗ 未通过') + '</b></div>' : '';
    return '<div class="cp-page"><div class="cp-mn">' +
      '<div class="cp-mntop"><div class="co"><b>设备调试</b>COMMISSIONING</div>' +
        '<div class="no">文档编号 <b>' + esc(o.docNo) + '</b><br>打印日期 <b>' + dayOf(global.todayStr()) + '</b></div></div>' +
      '<div class="cp-mntitle">调试<b>' + (o.kind === 'record' ? '记录' : '报告') + '</b></div>' +
      '<div class="cp-mnsub">' + esc(hasField('project') ? (o.projectName || '') : '') + '</div>' +
      '<div class="cp-mnmeta">' + meta.map(m =>
        '<div><div class="k">' + esc(m[0]) + '</div><div class="v">' + esc(m[1] || '—') + '</div></div>').join('') + '</div>' +
      segBanner(d) + round +
      tableHtml({ rows: o.rows, withStd: std, withDate: o.kind === 'report', bare: true, cls: 'cp-mntbl' }) +
      '<div class="cp-mnsum"><div><div class="k">' + (o.kind === 'report' ? '本阶段纳入' : '本页项数') + '</div>' +
        '<div class="v"><b>' + (o.kind === 'report' ? (o.total || o.rows.length) : o.rows.length) + '</b> 项</div></div>' +
        '<div><div class="k">' + (o.kind === 'report' ? '调试结论' : '本轮结果') + '</div>' +
        '<div class="v"><b>' + (o.kind === 'report' ? '合 格' : (o.round && o.round.result === 'passed' ? '全部通过' : '存在未通过项')) + '</b></div></div></div>' +
      signBlock('compact plain') +
      foot(o.page, o.pages, title, o.docNo) + '</div></div>';
  }

  // 工程台账（A4 横向）—— 现场用：黑底标题条 + 信息条 + 宽表
  function pageWide(o) {
    const d = o.dev;
    const std = (o.rows[0] || {}).standard != null;
    const title = o.kind === 'record' ? '调试记录' : '调试报告';
    const strip = [['设备名称', d.name], ['设备编号', d.code], ['规格型号', d.model],
      ['调试阶段', o.stageName]];
    if (hasField('location')) strip.push(['安装位置', d.install_location]);
    strip.push(['来源模板', d.template_name]);
    if (hasField('performer')) strip.push(['调试人员', o.performer]);
    assetMeta(d).forEach(x => strip.push(x));
    const ex = extrasOn();
    const round = o.round
      ? '<div class="cp-wd-round"><b>第 ' + o.round.no + ' / ' + o.round.total + ' 轮</b>' +
        '<span class="cp-tag ' + (o.round.result === 'passed' ? 'p' : 'f') + '">' +
        (o.round.result === 'passed' ? '✓ 通过' : '✗ 未通过') + '</span>' +
        '<span class="k">记录编号</span> ' + esc(o.round.record_no) +
        '<span class="k">时间</span> ' + esc(dtMin(o.round.at)) +
        (o.round.summary ? '<span class="sp"></span><span class="k">总结</span> ' + esc(o.round.summary) : '') + '</div>'
      : '';
    const concl = o.kind === 'report'
      ? '<div class="cp-wd-concl"><b>结论</b> 本阶段纳入 ' + (o.total || o.rows.length) + ' 项，均已取得通过记录。' +
        '<b class="ok">合 格</b></div>' : '';
    return '<div class="cp-page land cp-wd">' +
      '<div class="cp-wd-h"><div class="l"><b>' + title + '</b><span>COMMISSIONING ' +
        (o.kind === 'record' ? 'RECORD' : 'REPORT') + '</span></div>' +
        '<div class="r">' + esc(o.docNo) + '<br>' + dayOf(global.todayStr()) +
        qrBox('sm', qrText(o.docNo, d, o.stageName)) + '</div></div>' +
      (hasField('project') && o.projectName ? '<div class="cp-wd-proj">项目名称：<b>' + esc(o.projectName) + '</b></div>' : '') +
      '<div class="cp-wd-strip">' + strip.map(x =>
        '<div class="c"><div class="k">' + esc(x[0]) + '</div><div class="v">' + esc(x[1] || '—') + '</div></div>').join('') +
        '</div>' +
      (ex.length ? '<div class="cp-wd-ex">' + ex.map(e =>
        '<span><i>' + esc(e.label) + '</i>' + esc(e.value) + '</span>').join('') + '</div>' : '') +
      segBanner(d) + round +
      tableHtml({ rows: o.rows, withStd: std, withDate: o.kind === 'report', bare: false, cls: 'cp-wd-tbl' }) +
      '<div class="cp-wd-foot">' + concl + signBlock('compact') + '</div>' +
      foot(o.page, o.pages, title, o.docNo) + '</div>';
  }

  // 合订封面 / 摘要
  function coverPage(o) {
    return '<div class="cp-page"><div class="cp-cover"><div class="frame"></div><div class="inner">' +
      '<div class="top"><div class="co"><b>设备调试</b><span>COMMISSIONING</span></div>' +
        '<div class="kind">正 式 报 告</div></div>' +
      '<div class="mid"><div class="kicker">COMMISSIONING DOCUMENT</div>' +
        '<h1>设备调试报告</h1><div class="en">EQUIPMENT COMMISSIONING REPORT</div>' +
        '<div class="rule"></div><div class="proj"><b>' + esc(hasField('project') ? (o.projectName || '') : '') + '</b></div></div>' +
      '<div class="bottom"><div class="binfo">' +
        '<span>报告编号</span><b>' + esc(o.docNo) + '</b>' +
        '<span>调试阶段</span><b>' + esc(o.stageNames) + '</b>' +
        '<span>设备数量</span><b>' + o.devCount + ' 台' +
          (o.pending ? '（另 ' + o.pending + ' 台未完成）' : '') + '</b>' +
        '<span>编制日期</span><b>' + dayOf(global.todayStr()) + '</b>' +
        (extrasOn().length ? extrasOn().map(e => '<span>' + esc(e.label) + '</span><b>' + esc(e.value) + '</b>').join('') : '') +
      '</div><div class="seal">（盖章处）</div></div>' +
      '</div></div></div>';
  }

  function summaryPage(o) {
    const ex = extrasOn();
    const head = '<div class="cp-bh"><div class="l"><b>报告摘要' + (o.part === 2 ? '（续）' : '') + '</b>' +
      '<span>SUMMARY</span></div><div class="r">' + esc(o.docNo) + '</div></div>';

    if (o.part === 2) {
      const mt = o.combos.slice(0, 14);
      const nd = o.notDone.slice(0, 10);
      return '<div class="cp-page"><div class="cp-body">' + head +
        '<div class="cp-bsec"><b>三、阶段完成情况</b></div>' +
        '<table class="cp-tbl sm"><thead><tr><th class="c c-no2">#</th><th>设备编号</th><th>设备名称</th>' +
          '<th>调试阶段</th><th class="c c-num2">应有项</th><th class="c c-num2">已通过</th><th class="c c-st2">状态</th></tr></thead>' +
        '<tbody>' + mt.map((x, i) => '<tr><td class="c num">' + pad2(i + 1) + '</td>' +
          '<td class="data">' + esc(x.code) + '</td><td>' + esc(x.name || '') + '</td>' +
          '<td>' + esc(x.stage) + '</td><td class="c data">' + (x.expected == null ? '—' : x.expected) + '</td>' +
          '<td class="c data">' + (x.passed == null ? '—' : x.passed) + '</td>' +
          '<td class="res ' + (x.ok ? 'p' : 'f') + '">' + esc(x.state) + '</td></tr>').join('') +
        '</tbody></table>' +
        (o.combos.length > mt.length
          ? '<div class="cp-bmore">另有 ' + (o.combos.length - mt.length) + ' 个「设备 × 阶段」未列示。</div>' : '') +
        '<div class="cp-bsec"><b>四、未完成清单</b><br>' +
          (nd.length ? nd.map(x => '· ' + esc(x.device_code) + ' ' + esc(x.device_name || '') +
            ' — ' + esc(x.stage_name) + '：' + esc(notDoneText(x))).join('<br>')
            : '本批次无未完成项。') +
          (o.notDone.length > nd.length ? '<br>…另有 ' + (o.notDone.length - nd.length) + ' 组合未列示。' : '') +
        '</div>' +
        '<div class="cp-bnote">统计口径：报告中的「通过项」指该调试项在该阶段内<b>最后一次通过</b>的记录；' +
          '阶段最后一轮未通过的设备不进入正文，仅在本清单列明。</div>' +
        signBlock() + '</div>' + foot(o.page, o.pages, '调试报告', o.docNo) + '</div>';
    }

    const dv = o.devices.slice(0, 12);
    return '<div class="cp-page"><div class="cp-body">' + head +
      '<div class="cp-bsum">' +
        '<div class="k"><div class="n">' + o.devCount + '</div><div class="t">涉及设备（台）</div></div>' +
        '<div class="k"><div class="n">' + o.groupCount + '</div><div class="t">设备 × 阶段</div></div>' +
        '<div class="k"><div class="n">' + o.itemTotal + '</div><div class="t">应调项合计</div></div>' +
        '<div class="k"><div class="n">' + o.itemPassed + '</div><div class="t">已取得通过记录</div></div></div>' +
      '<div class="cp-bsec"><b>一、调试范围</b><br>本次报告覆盖 ' +
        (hasField('project') && o.projectName ? esc(o.projectName) : '本项目') + ' 的 ' + o.devCount + ' 台设备，调试阶段为 ' +
        esc(o.stageNames) + '。' + (ex.length ? '<br>' + esc(extrasLine()) : '') + '</div>' +
      '<div class="cp-bsec"><b>二、设备清单</b></div>' +
      '<table class="cp-tbl sm"><thead><tr><th class="c c-no2">#</th><th>设备编号</th><th>设备名称</th>' +
        '<th>规格型号</th><th>来源模板</th><th class="c c-st2">结果</th></tr></thead>' +
      '<tbody>' + dv.map((x, i) => '<tr><td class="c num">' + pad2(i + 1) + '</td>' +
        '<td class="data">' + esc(x.code) + '</td><td class="item">' + esc(x.name || '') + '</td>' +
        '<td>' + esc(x.model || '') + '</td><td>' + esc(x.template_name || '') + '</td>' +
        '<td class="res p">✓ 通过</td></tr>').join('') +
      '</tbody></table>' +
      (o.devices.length > dv.length
        ? '<div class="cp-bmore">另有 ' + (o.devices.length - dv.length) + ' 台未列示。</div>' : '') +
      (o.twoPart ? '' :
        '<div class="cp-bsec"><b>三、调试结论</b><br>纳入的 ' + o.groupCount +
          ' 个「设备 × 阶段」组合均已完成全部调试项并取得通过记录，结论：<b class="ok">合 格</b>。</div>') +
      (!o.twoPart ? '<div class="cp-bnote">统计口径：报告中的「通过项」指该调试项在该阶段内<b>最后一次通过</b>的记录。</div>' : '') +
      (!o.twoPart ? signBlock() : '') +
      '</div>' + foot(o.page, o.pages, '调试报告', o.docNo) + '</div>';
  }

  function notDoneText(x) {
    if (x.reason === 'no_record') return '无调试记录';
    if (x.reason === 'no_items') return '该设备无调试项（手工建档）';
    if (x.reason === 'last_failed') return '最后一轮未通过' + (x.detail && x.detail.length ? '（' + x.detail.join('、') + '）' : '');
    return (x.detail && x.detail.length ? x.detail.join('、') : '存在未取得通过记录的项');
  }

  // 矩阵（横向）—— 一个 (模板, 阶段) 组按 **设备列 × 调试项行** 双向切页。
  // ⚠️ 只按设备分页是不够的：30 项模板会让页面高达 293mm（A4 横向可用仅 185mm），
  //    打印时表格被顶到下一张、页脚写着「第 1 / 4 页」实际出 5 张纸（2026-10-20 实测）。
  function matrixPage(o, group, slice, gi, gt, rows, ri, rt) {
    const all = group.devices[0].items || [];
    const std = all.length > 0 && all[0].standard != null;
    const cont = gi > 0 || ri > 0;
    const head = '<thead><tr><th class="c c-no">序号</th><th class="l c-name">调试项目</th>' +
      (std ? '<th class="l c-std">标准要求</th>' : '') +
      // 列头两行：设备编号 + **实物码**（一件一码，列才可辨；§7.6「矩阵版式」）
      slice.map(d => '<th class="c">' + esc(d.code) +
        '<br><span class="u-fs11 mono">' + esc(d.asset_code || '未绑定') + '</span></th>').join('') +
      '</tr></thead>';
    const body = '<tbody>' + rows.map(it => {
      const cells = slice.map(d => {
        const hit = (d.items || []).find(x => x.item_no === it.item_no);
        return '<td>' + (hit
          ? '<span class="cell p"><span class="g">✓</span><span class="v">' + esc(hit.test_data || '') + '</span></span>'
          : '<span class="cell n"><span class="g">—</span><span class="v">未调</span></span>') + '</td>';
      }).join('');
      return '<tr><td class="c num">' + pad2(it.item_no) + '</td>' +
        '<td class="l item">' + esc(it.item_name) + '</td>' +
        (std ? '<td class="l">' + esc(it.standard || '') + '</td>' : '') + cells + '</tr>';
    }).join('') + '</tbody>';
    const ex = extrasOn();
    const tag = [];
    if (gt > 1) tag.push('设备组 ' + (gi + 1) + '/' + gt);
    if (rt > 1) tag.push('项目 ' + (ri + 1) + '/' + rt);
    return '<div class="cp-page land">' +
      '<div class="cp-mxh"><div class="l"><b>调试报告 · 矩阵对照' + (cont ? '（续）' : '') + '</b>' +
        '<span>' + (hasField('project') && o.projectName ? esc(o.projectName) + '　|　' : '') +
        esc(group.stage_name) + '　|　同一模板：' + esc(group.template_name || '—') +
        (tag.length ? '　|　' + tag.join('　|　') : '') + '</span></div>' +
        '<div class="r">报告编号 <b>' + esc(o.docNo) + '</b><br>第 <b>' + o.page + '</b> / ' + o.pages + ' 页</div></div>' +
      (ex.length ? '<div class="cp-mxextra">' + ex.map(e =>
        '<span><i>' + esc(e.label) + '</i>' + esc(e.value) + '</span>').join('') + '</div>' : '') +
      '<table class="cp-tbl mx ' + (std ? '' : 'no-std') + '">' + head + body + '</table>' +
      '<div class="cp-mxlegend"><span><b>✓</b> 通过（格内为最后一次通过的实测值）</span>' +
        '<span><b>—</b> 无通过记录</span><span>共 ' + slice.length + ' 台 · ' +
        (ri === 0 ? all.length : rows.length) + ' 项' + (rt > 1 ? '（本页 ' + rows.length + ' 项）' : '') + '</span>' +
        '<span class="sp"></span>' +
        qrBox('sm', 'CP|' + o.docNo + '|' + group.stage_name + '|' + slice.map(d => d.code).join(',')) +
        '</div>' +
      '<div class="cp-mxconcl"><div class="c">本表将同一模板生成的设备并排列示，便于横向比对离散度。结论：' +
        '<b>本表设备 ' + all.length + ' 项均取得通过记录</b>。</div>' +
        signBlock('compact') + '</div>' +
      foot(o.page, o.pages, '调试报告', o.docNo) + '</div>';
  }

  // ---------------------------------------------------------------- 组装
  // 两段式：先算「页面描述」（此时页数已知），再逐页渲染 ——
  // ⚠️ 不要先生成 HTML 再回填页码：页数在生成过程中未知，回填只能靠字符串替换（脆且易漏）。
  function buildSpecs() {
    const p = S.payload;
    if (!p || (!p.groups.length && !p.not_done.length)) return [];
    const doc = repNo();
    const pn = projName();
    const stageNames = [...new Set([...S.stageSel].map(id => {
      const s = S.stages.find(x => x.id === id);
      return s ? s.name : '';
    }).filter(Boolean))].join(' / ');
    const base = { projectName: pn, docNo: doc, stageNames };
    const specs = [];
    // 行数必须与版式绑定：横向可用高只有 185mm，沿用纵向的 18/19 行会裁页
    const rowsPer = (kind) => (S.tpl === 'wide' ? 13 : (kind === 'record' ? 18 : 19));
    const type = S.tpl === 'minimal' ? 'minimal' : (S.tpl === 'wide' ? 'wide' : 'classic');

    if (S.mode === 'record') {
      p.groups.forEach(g => {
        g.devices.forEach(d => {
          (d.rounds || []).forEach((r, ri) => {
            chunk(r.items || [], rowsPer('record')).forEach(rows => {
              specs.push({
                type,
                d: Object.assign({}, base, {
                  kind: 'record', dev: d, stageName: g.stage_name, rows,
                  projectName: d.project_name || base.projectName,
                  performer: r.performed_by_name || r.performer_name || '',
                  round: { no: ri + 1, total: d.rounds.length, result: r.result,
                           record_no: r.record_no, at: r.performed_at, summary: r.summary },
                  docNo: docNoOf(d, g),
                }),
              });
            });
          });
        });
      });
      return specs;
    }

    if (S.merge === 'matrix') {
      p.groups.forEach(g => {
        const devs = g.devices;
        const all = (devs[0] && devs[0].items) || [];
        // 设备列均衡切（7 → 4+3），再按行切（30 项 → 11+11+8）；两个维度都要切
        const devPages = Math.ceil(devs.length / MAX_MATRIX_COLS);
        const perDev = Math.ceil(devs.length / devPages);
        const rowChunks = chunk(all, MAX_MATRIX_ROWS);
        chunk(devs, perDev).forEach((slice, gi) => {
          rowChunks.forEach((rows, ri) => {
            specs.push({
              type: 'matrix', group: g, slice, gi, gt: devPages,
              rows, ri, rt: rowChunks.length, base,
            });
          });
        });
      });
      return specs;
    }

    const devCount = new Set(p.groups.flatMap(g => g.devices.map(d => d.id))).size;
    if (S.merge === 'book') {
      const devs = [];
      const seen = new Set();
      p.groups.forEach(g => g.devices.forEach(d => {
        if (!seen.has(d.id)) {
          seen.add(d.id);
          devs.push({ code: d.code, name: d.name, model: d.model, template_name: d.template_name });
        }
      }));
      const notDone = p.not_done || [];
      const combos = [];
      p.groups.forEach(g => g.devices.forEach(d => combos.push({
        code: d.code, name: d.name, stage: g.stage_name,
        expected: (d.items || []).length, passed: (d.items || []).length,
        ok: true, state: '✓ 完成',
      })));
      notDone.forEach(x => combos.push({
        code: x.device_code, name: x.device_name, stage: x.stage_name,
        expected: null, passed: null, ok: false, state: notDoneShort(x),
      }));
      const twoPart = notDone.length > 0;
      specs.push({ type: 'cover', base: Object.assign({ devCount, pending: new Set(notDone.map(x => x.device_id)).size }, base) });
      const sumBase = Object.assign({
        devCount,
        groupCount: combos.length,
        itemTotal: p.stats.item_total || 0,
        itemPassed: p.stats.item_passed || 0,
        notDone, combos, devices: devs, twoPart,
      }, base);
      specs.push({ type: 'summary', part: 1, base: sumBase });
      if (twoPart) specs.push({ type: 'summary', part: 2, base: sumBase });
    }
    p.groups.forEach(g => {
      g.devices.forEach(d => {
        chunk(d.items || [], rowsPer('report')).forEach(rows => {
          specs.push({
            type,
            d: Object.assign({}, base, {
              kind: 'report', dev: d, stageName: g.stage_name, rows,
              projectName: d.project_name || base.projectName,
              performer: d.performer_name || '', total: (d.items || []).length,
              docNo: docNoOf(d, g),
            }),
          });
        });
      });
    });
    return specs;
  }

  function notDoneShort(x) {
    if (x.reason === 'no_record') return '无记录';
    if (x.reason === 'no_items') return '无调试项';
    if (x.reason === 'last_failed') return '最后一轮未通过';
    return '有项未通过';
  }

  function renderSpec(s, i, total) {
    const page = i + 1;
    if (s.type === 'cover') return coverPage({
      projectName: s.base.projectName, docNo: s.base.docNo,
      stageNames: s.base.stageNames, devCount: s.base.devCount, pending: s.base.pending });
    if (s.type === 'summary') return summaryPage(Object.assign({ page, pages: total }, s.base, { part: s.part || 1 }));
    if (s.type === 'matrix') {
      return matrixPage(Object.assign({ page, pages: total }, s.base),
        s.group, s.slice, s.gi, s.gt, s.rows, s.ri, s.rt);
    }
    const fn = s.type === 'minimal' ? pageMinimal : (s.type === 'wide' ? pageWide : pageClassic);
    return fn(Object.assign({ page, pages: total }, s.d));
  }

  /** 提示条：后端 warnings（同组项不一致 / 阶段跨项目）+ 记录模式下「无记录」的组合。
   *  原先后端算出的 warnings 前端 0 引用，等于守卫不存在（2026-10-20 审查）。 */
  function renderWarnings(p) {
    const box = document.getElementById('cp_warn');
    if (!box) return;
    const list = (p && p.warnings) || [];
    const extra = [];
    if (!S.includeVoid) {
      const voids = S.devices.filter(d => d.is_void && S.devSel.has(d.id));
      if (voids.length) {
        extra.push('已勾选 ' + voids.length + ' 台作废设备（' + voids.slice(0, 3).map(d => d.code).join('、') +
          (voids.length > 3 ? ' 等' : '') + '），默认不纳入打印；需要打印请勾「含作废设备」');
      }
    }
    if (p && S.mode === 'record' && (p.not_done || []).length) {
      const codes = p.not_done.slice(0, 3).map(x => x.device_code + '/' + x.stage_name).join('、');
      extra.push('另有 ' + p.not_done.length + ' 个「设备 × 阶段」没有调试记录，未纳入记录' +
        (codes ? '（' + codes + (p.not_done.length > 3 ? ' 等' : '') + '）' : ''));
    }
    const all = list.concat(extra);
    box.classList.toggle('hidden', !all.length);
    box.innerHTML = all.length
      ? '<b>提示</b><ul>' + all.map(x => '<li>' + esc(x) + '</li>').join('') + '</ul>' : '';
  }

  function renderPreview() {
    const stack = document.getElementById('cp_stack');
    if (!stack) return;
    renderWarnings(S.payload);
    if (!segMode() && (!S.devSel.size || !S.stageSel.size)) {   // F3-01：段模式豁免（与 reloadPayload 同判据）
      stack.innerHTML = '<div class="cp-empty">请至少选择 1 台设备与 1 个调试阶段。</div>';
      S.lastHtml = '';
      applyZoom();
      return;
    }
    if (S.busy) return;      // 取数中：保留上一版纸面，由 .loading 角标表达（勿清空，否则纸面高度塌陷、缩放补偿失准）
    const p = S.payload;
    if (!p) { stack.innerHTML = '<div class="cp-empty">暂无数据。</div>'; S.lastHtml = ''; return; }
    if (!p.groups.length) {
      const why = (p.not_done || []).length
        ? '所选范围内没有「阶段已通过」的设备，暂无可出具的报告。'
        : '所选设备在这些阶段内没有调试记录。';
      stack.innerHTML = '<div class="cp-empty">' + why +
        ((p.not_done || []).length ? '<br>未完成组合 ' + p.not_done.length + ' 个。' : '') + '</div>';
      S.lastHtml = '';
      applyZoom();
      return;
    }
    const specs = buildSpecs();
    if (!specs.length) {
      stack.innerHTML = '<div class="cp-empty">所选范围内没有可打印的内容。</div>';
      S.lastHtml = '';
      applyZoom();
      return;
    }
    S.lastHtml = specs.map((s, i) => renderSpec(s, i, specs.length)).join('');
    stack.innerHTML = S.lastHtml;
    applyZoom();
  }

  /** 缩放只写 CSSOM（CSP 不管 style 属性赋值），容器尺寸同步补偿，避免预览区留大片空白。 */
  function applyZoom() {
    const zoom = document.getElementById('cp_zoom');
    const stack = document.getElementById('cp_stack');
    if (!zoom || !stack) return;
    zoom.style.transform = 'scale(' + S.zoom + ')';
    const w = Math.max(stack.scrollWidth || 0, 794);
    const h = stack.scrollHeight || 1123;
    zoom.style.width = w + 'px';
    zoom.style.height = (h * S.zoom) + 'px';
    const v = document.getElementById('cp_zoomv');
    if (v) v.textContent = Math.round(S.zoom * 100) + '%';
  }

  // ---------------------------------------------------------------- 打印
  function doPrint() {
    if (!S.lastHtml) { toast('没有可打印的内容'); return; }
    const area = document.getElementById('printArea');
    const modal = document.getElementById('printModal');
    if (!area || !modal) { toast('打印容器缺失'); return; }
    area.innerHTML = S.lastHtml;
    modal.classList.add('show');
    window.print();
  }

  // ---------------------------------------------------------------- 事件（供 inline_events 委托）
  /** 两棵树（项目树 + 系统树）共同决定「当前范围内的设备」→ 批量勾选。
   *  ⚠️ 与后端 MAX_DEVICES 对齐：超限不静默丢，明确告知并截断（原来会直接 422）。
   */
  function applyScope() {
    let ids = scopedDevices().map(d => d.id);
    if (ids.length > MAX_PICK) {
      toast('单次最多 ' + MAX_PICK + ' 台，已选前 ' + MAX_PICK + ' 台；其余请按子节点分批打印');
      ids = ids.slice(0, MAX_PICK);
    }
    S.devSel = new Set(ids);
    sanitizeStages(true);
    paintTree(); paintCatTree(); paintDevs(); paintStages(); paintPanel();
    scheduleReload();      // 连点合并；左侧已同步重绘，右边只是取数
  }
  function pickNode(id) {
    S.nodeId = (S.nodeId === id) ? null : id;
    if (S.nodeId) S.treeOpen.add(S.nodeId);
    applyScope();
  }
  /** 系统树选分类：口径与调试台账页一致（点分类名 = 按该分类含子级筛设备，再点一次取消）。
   *  `id = 0` = 项目分组行「全部系统」⇒ 取消分类筛选。
   */
  function pickCat(id) {
    S.catTplId = null;
    S.catId = (!id) ? null : ((S.catId === id) ? null : id);
    if (S.catId) {
      const c = catById(S.catId);
      if (c) { S.catTreeOpen.add(c.id); S.catTreeOpen.add(c.parent_id); }
    }
    applyScope();
  }
  /** 系统树选模板：按该模板筛设备（模板挂在分类下，语义更窄）。 */
  function pickCatTpl(id) {
    S.catId = null;
    S.catTplId = (S.catTplId === id) ? null : id;
    applyScope();
  }
  function toggleFold(id, ev) {
    if (ev && ev.stopPropagation) ev.stopPropagation();
    if (S.treeOpen.has(id)) S.treeOpen.delete(id); else S.treeOpen.add(id);
    paintTree();
  }
  /** 只更新「每阶段 N 台」的提示文字，**不重建 input**。
   *  ⚠️ 在 `change` 里重渲整列会把正被点的那只 checkbox 换掉，label 的激活行为再转发一次点击，
   *     结果就是「点一下像没反应（勾了又弹回）」—— 2026-10-20 冒烟实测。 */
  function paintStageHints() {
    document.querySelectorAll('#cp_stages .cp-row').forEach(row => {
      const cb = row.querySelector('input');
      const hint = row.querySelector('.hint');
      if (!cb || !hint) return;
      let sid = 0;
      try { sid = JSON.parse(cb.getAttribute('data-args'))[0]; } catch (e) { return; }
      const s = S.stages.find(x => x.id === sid);
      if (!s) return;
      const n = S.devices.filter(d => S.devSel.has(d.id) && d.project_root_id === s.project_id).length;
      hint.textContent = s.is_active ? (n ? n + ' 台' : '—') : '已停用';
    });
  }

  function paintDevCnt() {
    const cnt = document.getElementById('cp_devcnt');
    if (cnt) cnt.textContent = '已选 ' + S.devSel.size;
  }

  function toggleDev(id, el) {
    if (el && el.checked) {
      if (S.devSel.size >= MAX_PICK) {
        toast('单次最多 ' + MAX_PICK + ' 台；请取消其它设备或按节点分批');
        el.checked = false;
        return;
      }
      S.devSel.add(id);
    } else S.devSel.delete(id);
    const lab = el && el.closest ? el.closest('.cp-dev') : null;
    if (lab) lab.classList.toggle('on', !!(el && el.checked));
    const nStage = S.stageSel.size;
    sanitizeStages(false);
    paintDevCnt();
    // 跨项目勾设备会把失效阶段剪掉 ⇒ 阶段列必须重画；否则只改数字（避免动到正在点的 input）
    if (S.stageSel.size !== nStage) paintStages(); else paintStageHints();
    scheduleReload();      // 连续勾选合并：避免逐台点击时发出请求风暴
  }
  function toggleStage(id, el) {
    if (el && el.checked) S.stageSel.add(id); else S.stageSel.delete(id);
    scheduleReload();      // 勾选态由浏览器自己维护，勿重渲列表
  }
  function toggleVoid(el) {
    S.includeVoid = !!(el && el.checked);
    scheduleReload();
  }
  function toggleField(k, el) {
    if (el && el.checked) S.fields.add(k); else S.fields.delete(k);
    renderPreview();
  }
  /** 独立入口：按装配段打印（换下件凭证）。
   *
   *  调用方两处（§7.6 实现要点 B 第 8 条）：
   *    ① 资产详情「调试历史」每段的「打印此件调试记录」（手里拿着换下来的件，最顺）；
   *    ② 设备详情「更换历史」每行的「打印该件凭证」（从台账找到机器，看它换过哪些件）。
   *  ⚠️ 两者走**同一个函数、同一个端点、同一套渲染**：结论口径只允许存在一处，
   *     否则同一个「取最新」的 bug 要修两遍、必漏一处。
   *  ⚠️ 这里**不写死 mode**：调用方可传 `mode:'record'`（打记录）或 `'report'`（打报告）；
   *     打报告仍要 `commissioning:report`，由端点 403，前端把提示原样显示（不做界面级收紧）。 */
  async function openSegments(ids, opts) {
    const list = (ids || []).map(Number).filter(n => n > 0);
    if (!list.length) { toast('请选择要打印的装配段'); return; }
    S.scope = 'segments';
    S.segSel = new Set(list);
    S.merge = 'single';
    S.mode = (opts && opts.mode) === 'report' ? 'report' : 'record';
    S.payload = null;
    try {
      if (global.App && global.App.showCommissioning) await global.App.showCommissioning();
      if (global.Commissioning && global.Commissioning.setTab) global.Commissioning.setTab('print');
    } catch (e) {
      toast('打开打印页失败：' + ((e && e.message) || e));
    }
  }

  /** 退出独立入口，回到「按设备 × 阶段」的主流程。 */
  function exitSegments() {
    S.scope = 'current';
    S.segSel = new Set();
    S.payload = null;
    render();
  }

  function setMode(m) {
    if (m === 'report' && !canReport()) { toast('需要 commissioning:report 权限'); return; }
    if (S.mode === m) return;
    if (m === 'record') {
      if (S.merge !== 'single') S.lastMerge = S.merge;
      S.merge = 'single';
    } else {
      S.merge = S.lastMerge || 'single';
    }
    S.mode = m;
    paintPanel();
    reloadPayload();
  }
  function setMerge(m) {
    S.merge = m;
    // 合订册不能混横向页：封面/摘要是纵向，整册只能一个 @page 方向
    if (m === 'book' && S.tpl === 'wide') S.tpl = 'classic';
    paintPanel();
    reloadPayload();
  }
  function setTpl(k) {
    if (k === 'wide' && S.merge === 'book' && S.mode === 'report') {
      toast('工程台账是 A4 横向，不能与纵向封面合订；请改用「逐台」或「矩阵」');
      return;
    }
    S.tpl = k;
    paintPanel();
    renderPreview();
  }
  function setSignKind(i, v) { if (S.signs[i]) { S.signs[i].kind = v; renderPreview(); } }
  function setSignName(i, v) { if (S.signs[i]) { S.signs[i].name = v; renderPreview(); } }
  function moveSign(i, d) {
    const j = i + d;
    if (j < 0 || j >= S.signs.length) return;
    const t = S.signs[i]; S.signs[i] = S.signs[j]; S.signs[j] = t;
    paintSigns(); renderPreview();
  }
  function delSign(i) { S.signs.splice(i, 1); paintSigns(); renderPreview(); }
  function addSign() {
    S.signs.push({ kind: '其他', name: '' });
    paintSigns(); renderPreview();
  }
  function toggleExtra(i, el) {
    if (!S.extras[i]) return;
    S.extras[i].on = !!(el && el.checked);
    renderPreview();
  }
  function setExtraLabel(i, v) { if (S.extras[i]) { S.extras[i].label = v; renderPreview(); } }
  function setExtraValue(i, v) { if (S.extras[i]) { S.extras[i].value = v; renderPreview(); } }
  function delExtra(i) { S.extras.splice(i, 1); paintExtras(); renderPreview(); }
  function addExtra() {
    S.extras.push({ label: '', value: '', on: true });
    paintExtras(); renderPreview();
  }
  function zoomIn() { S.zoom = Math.min(1.4, +(S.zoom + 0.06).toFixed(2)); applyZoom(); }
  function zoomOut() { S.zoom = Math.max(0.5, +(S.zoom - 0.06).toFixed(2)); applyZoom(); }

  // F3-05：登出复位（auth.logout 调用）—— S 含跨账号数据（所选设备/阶段、签署单位名、补充信息、预览载荷）。
  global.CPrintReset = function () {
    _reqSeq += 1;                    // 作废在飞取数
    if (_reloadTimer) { clearTimeout(_reloadTimer); _reloadTimer = 0; }
    S.loaded = false;
    S.nodes = []; S.devices = []; S.stages = []; S.templates = [];
    S.cats = []; S.catTpls = [];
    S.nodeId = null; S.catId = null; S.catTplId = null;
    S.devSel = new Set(); S.stageSel = new Set();
    S.mode = 'report'; S.merge = 'single'; S.lastMerge = 'single'; S.tpl = 'classic';
    S.fields = new Set(['project', 'location', 'performer', 'sign', 'qr', 'page', 'segment']);
    S.scope = 'current'; S.segSel = new Set();
    S.includeVoid = false; S.stageInit = false;
    S.warnings = [];
    S.signs = [{ kind: '建设单位', name: '' }, { kind: '监理单位', name: '' }, { kind: '施工单位', name: '' }];
    S.extras = []; S.payload = null; S.lastHtml = '';
    S.zoom = 0.82; S.busy = false;
    S.treeOpen = new Set(); S.treeFold = new Set();
    S.catTreeOpen = new Set(); S.catTplOpen = new Set();
  };

  global.CPrint = {
    render,
    pickNode, toggleFold, pickCat, pickCatTpl, toggleCatFold,
    toggleDev, toggleStage, toggleVoid, toggleField,
    setMode, setMerge, setTpl,
    setSignKind, setSignName, moveSign, delSign, addSign,
    toggleExtra, setExtraLabel, setExtraValue, delExtra, addExtra,
    zoomIn, zoomOut, doPrint,
    openSegments, exitSegments,
  };
})(window);
