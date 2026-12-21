// http.js —— HTTP 层（阶段1 T01 抽取）
// 设计见 docs/system_design_frontend_modularization.md
// 依赖 common.js（提供 window.A / window.toast / window._defaultApiBase），auth.js 提供 window.logout（运行时已就绪）。
// 媒体令牌方案 B：<img>/<a> 直连媒体端点（/uploads、/api/qr/*）时 ?token= 携带媒体专用令牌（scope=media、5 分钟），
// 主令牌不再进 URL；媒体令牌尚未取到（首次加载 / 换新失败）时兜底用主令牌，
(function (global) {
  'use strict';
  'use strict';

  // 媒体令牌拼接：优先媒体令牌，缺失兜底主令牌。
  // ⚠️ 必须**按 URL 现有形态**选分隔符：像 `/api/qr?text=…&size=4` 这种**已带查询串**的地址，
  //   若无脑追加 `?token=`，服务端只把第一个 `?` 之后当查询串 ⇒ 实际参数是 `size=4?token=…`，
  //   `token` 根本取不到 ⇒ **401**，浏览器里就是坏图（`R-0103`，2026-09-24 实测；
  //   当时打印模板的二维码整块扫不出来，且失败是静默的 —— 只有一条 401 日志）。
  //   ⇒ 已带 `?` 的一律用 `&` 续接。将来新增调用点若带 query，无需再关心这件事。
  function up(u){
    const A = global.A;
    const tk = (A && A.mediaToken) || (A && A.token);
    if(!tk) return u;
    return u + (u.indexOf("?") >= 0 ? "&" : "?") + "token=" + encodeURIComponent(tk);
  }

  // 媒体令牌静默换新：主令牌鉴权 POST /auth/media-token。in-flight 去重防并发重复签发。
  let _mediaRenewing = null;
  function renewMediaToken(){
    const A = global.A;
    if(_mediaRenewing) return _mediaRenewing;
    _mediaRenewing = (async () => {
      try{
        const r = await fetch(A.base + "/auth/media-token", { method:"POST",
          headers:{ "Authorization":"Bearer " + A.token } });
        if(r.ok){ const j = await r.json();
          A.mediaToken = j.media_token; A.mediaExp = Date.now() + (j.media_expires_in || 300) * 1000; }
      }catch(e){ /* 网络异常：下次触发再试，媒体令牌尚有余量时无感 */ }
      finally{ _mediaRenewing = null; }
    })();
    return _mediaRenewing;
  }

  // 周期检查（30s）+ 页面回前台立即检查：余量 <90s 即换新，确保 up() 同步拼接时媒体令牌几乎总是有效
  setInterval(() => {
    const A = global.A;
    if(A && A.token && A.mediaExp && A.mediaExp - Date.now() < 90000) renewMediaToken();
  }, 30000);
  document.addEventListener("visibilitychange", () => {
    const A = global.A;
    if(!document.hidden && A && A.token && A.mediaExp && A.mediaExp - Date.now() < 90000) renewMediaToken();
  });
  // 登录框默认填当前站点地址（同源部署：本地 127.0.0.1:8000 / 云端自动为公网地址）
  try{ const _el = document.getElementById("apiUrl"); if(_el && !_el.value) _el.value = global._defaultApiBase(); }catch(e){}

  // 写请求的「在途去重」（2026-10-28 并发审计 B5）。
  //
  // 场景：按钮未禁用 / 手抖连点 / 触控板双击 ⇒ 同一秒内发出两条完全相同的 POST。
  // 后端创建类接口**没有幂等键**（移交、下单、收款、批量生成…），两条都会落库，
  // 产生重复业务单据。这里按「方法 + URL + 请求体」复用同一个在途 Promise：
  // 第二条不发出去，直接拿第一条的结果。
  //
  // ⚠️ 只在**请求在途期间**去重（settle 后立即删除），因此「先提交一条、等它回来、
  //    再提交第二条」不受影响；这不是限流，也不改变任何接口语义。
  // ⚠️ GET 不去重（并发读多份列表是正常行为）。
  const _inflight = new Map();

  // ---------- 请求超时（2026-11-21 复查新增） ----------
  // 背景：此前 fetch 不带 signal ⇒ 后端卡死/网络半开时 Promise **永不 settle**，后果不止
  // 「按钮一直转」：上面 `_inflight` 的 key 只在 settle 时删除 ⇒ 该 key 被永久占据，
  // 此后所有「同方法 + 同 URL + 同 body」的写请求都直接复用那个挂起的 Promise，
  // 用户重试也救不回来（按钮永久 disabled，且没有任何报错）。
  //
  // 取值依据：后端所有**长耗时**任务（全量重清洗 `reclean-all` 等）都只入队、不在请求里跑
  // （见 `app/routers/ingest.py::reclean_all` docstring），JSON 端点均为秒级 ⇒ 30s 足够。
  // 上传单独放宽到 360s：单文件上限 100MB（`app/config.py::MAX_UPLOAD_BYTES`），
  // 3 Mbps 上行约 270s，再低会误杀正常上传（2026-12-17 随 64MB→100MB 同步上调）。
  const DEFAULT_TIMEOUT_MS = 30000;
  const UPLOAD_TIMEOUT_MS = 360000;

  /** 把超时/取消包装成带 `status=0` 的普通 Error。
   *  - 调用方既有的 `catch(e){ toast("…" + e.message) }` 能直接拿到可读文案；
   *  - `status=0` 让「403 缺权限」的分支（读 `e.status`）不会误命中；
   *  - `cause` 保留原始 DOMException，便于在控制台追栈（不参与任何业务判断）。
   *
   *  ⚠️ `timed` 的含义与必要性（2026-11-21 据 MDN BCD 实测补）：
   *  `AbortSignal.timeout()` 在 **Chrome/Edge 103–123 是部分实现** —— 超时抛的是
   *  `AbortError` 而不是 `TimeoutError`（124 起才修正；Safari 16+ / Firefox 100+ 无此问题）。
   *  本项目**没有任何「用户主动取消请求」的入口** ⇒ 只要超时信号是我们挂的（`timed === true`），
   *  此刻的 `AbortError` 必然是超时，若按名字字面判成「请求已取消」，用户会看到完全错误的原因。
   *  真出现用户取消时 `timed` 为 false，仍走「请求已取消」分支。 */
  function _netErr(e, timed){
    if(e && (e.name === "TimeoutError" || e.name === "AbortError")){
      const isTimeout = (e.name === "TimeoutError") || (timed === true);
      const err = new Error(isTimeout ? "请求超时，请稍后重试" : "请求已取消", { cause: e });
      err.status = 0;
      err.timeout = isTimeout;
      return err;
    }
    return e;
  }

  /** 给 fetch 选项挂超时信号，并返回「本次是否挂了死线」。
   *  - 调用方自带 `signal` ⇒ 原样放行、`timed=false`（复合取消应由调用方用 `AbortSignal.any`
   *    决定，此处静默覆盖会吞掉调用方的取消意图）；
   *  - `opt.timeout` 可按次覆盖（毫秒）；`timeout: 0` 表示本请求不限时；
   *  - `timeout` 不是 fetch 的合法成员，挂信号前必须摘掉，避免污染 RequestInit。 */
  function _withTimeout(opt, fallbackMs){
    const rest = { ...opt };
    delete rest.timeout;
    if(opt.signal) return { init: rest, timed: false };
    const ms = (opt.timeout === 0) ? 0 : (opt.timeout || fallbackMs);
    if(!ms) return { init: rest, timed: false };
    rest.signal = AbortSignal.timeout(ms);
    return { init: rest, timed: true };
  }

  // ---------- 错误明细中文化（2026-12-10） ----------
  // FastAPI / Pydantic 的 422 `detail` 是 `[{loc, msg, type, ctx}]`，`msg` **恒为英文**
  // （"Input should be greater than 0"）。此前原样塞进 `Error.message` ⇒ 直接漏到界面上。
  // 这里按 `type` 翻成中文 + 保留字段名（`loc` 末段）作定位；原文挂在 `err.raw` 供 console 追。
  const _PYD_ZH = {
    missing: "必填",
    greater_than: "必须大于", greater_than_equal: "必须大于等于",
    less_than: "必须小于", less_than_equal: "必须小于等于",
    int_parsing: "必须是整数", float_parsing: "必须是数字", decimal_parsing: "必须是数字",
    bool_parsing: "必须是布尔值",
    string_type: "必须是文本", int_type: "必须是整数", float_type: "必须是数字",
    string_too_short: "长度不足", string_too_long: "长度超限",
    literal_error: "取值不在允许范围内", enum: "取值不在允许范围内",
    date_parsing: "日期格式不正确", datetime_parsing: "日期时间格式不正确",
    json_invalid: "请求体不是合法 JSON", model_attributes_type: "请求体结构不正确",
  };
  function _detailText(d){
    if(Array.isArray(d)){
      return d.map(x=>{
        if(!x || typeof x!=="object") return String(x);
        const loc=(x.loc||[]).filter(p=>["body","query","path","header"].indexOf(p)<0);
        const field=loc.length?String(loc[loc.length-1]):"";
        const ctx=x.ctx||{};
        const base=_PYD_ZH[x.type];
        let zh="";
        if(base){
          // 带阈值的类型把 ctx 里的界限拼进去（greater_than → ctx.gt）
          const lim=(ctx.gt!=null?ctx.gt:(ctx.ge!=null?ctx.ge:(ctx.lt!=null?ctx.lt:(ctx.le!=null?ctx.le:(ctx.min_length!=null?ctx.min_length:ctx.max_length)))));
          zh=(lim==null)?base:(base+" "+lim);
        }else{
          zh=x.msg||"输入不合法";   // 未收录的类型：保留原文，但至少带字段名
        }
        return field?(field+"："+zh):zh;
      }).join("；");
    }
    if(d==null) return "";
    return (typeof d==="string")?d:JSON.stringify(d);
  }

  // 统一 fetch 封装：自动注入 JWT、401 失效处理、4xx/5xx 统一报错。
  // `_request` 返回 { data, r } 以便需要响应头（分页总数 X-Total-Count）的调用方复用同一套错误处理。
  async function _request(path, opt = {}){
    const A = global.A;
    const url = A.base + path;
    const method = (opt.method || "GET").toUpperCase();
    const bodyKey = typeof opt.body === "string" ? opt.body : "";
    const key = method === "GET" ? null : (method + " " + url + " " + bodyKey);
    if(key && _inflight.has(key)) return _inflight.get(key);

    const run = (async () => {
      const headers = { "Content-Type":"application/json" };
      if(A.token) headers["Authorization"] = "Bearer " + A.token;
      const t = _withTimeout(opt, DEFAULT_TIMEOUT_MS);
      let r;
      try{
        r = await fetch(url, { ...t.init, headers });
      }catch(e){
        throw _netErr(e, t.timed);   // 超时 / 取消 / 网络异常统一从这里出
      }
      if(r.status === 401){ global.toast("登录已失效，请重新登录"); global.logout(); throw new Error("401"); }
      // ⚠️ 响应体读取同样受 signal 约束：headers 已到、body 卡住时 `r.json()` 会抛 AbortError。
      //    旧写法一律吞成 `data=null` ⇒ 会以「成功但空数据」返回，比报错更难查。此处显式透出。
      let data = null;
      try{ data = await r.json(); }
      catch(e){ if(e && (e.name === "TimeoutError" || e.name === "AbortError")) throw _netErr(e, t.timed); }
      if(!r.ok){
        const d = data && (data.detail); const msg = d ? _detailText(d) : ("HTTP " + r.status);
        // ⚠️ **把状态码挂到错误上**（2026-09-26）：调用方要区分「403 无权限」与「其它失败」
        //    —— 前者该给一条"你缺什么权限"的可见提示，后者才是"加载失败"。
        //    只靠 `e.message` 字面匹配是脆的（后端文案一改就静默失效）。
        //    既有 catch 分支不读 `status` ⇒ 本改动对它们是 no-op。
        const err = new Error(msg);
        err.status = r.status;
        err.raw = data;   // 原文（含英文 msg / loc），排查时看它，不往界面漏
        throw err;
      }
      return { data, r };
    })();

    if(key){
      _inflight.set(key, run);
      // 用 then(ok, err) 而非 finally：both 分支都消化掉，避免派生出未处理的 rejection。
      run.then(() => _inflight.delete(key), () => _inflight.delete(key));
    }
    return run;
  }

  async function api(path, opt = {}){
    const { data } = await _request(path, opt);
    return data;
  }

  /**
   * 列表分页取数（配套 `Pager`，2026-10-27）。
   *
   * 后端所有列表端点走 helpers.paginate / paginate_rows，会在响应头回传 `X-Total-Count`。
   * `api()` 只回包体、丢头 ⇒ 前端拿不到总数，没法做「共 N 条 / 第 x/y 页」。
   * 本函数补这一层：返回 `{ rows, total }`，其余错误处理与 `api()` 完全一致（同一 `_request`）。
   *
   * @param {string} path 可已带查询串（如 `/attachments/archive?q=xx`），本函数按需用 & 续接
   * @param {{limit?:number, offset?:number}} opts
   * @returns {Promise<{rows:any[], total:number}>}
   *   缺 `X-Total-Count`（响应头被代理剥离 / 端点未分页）时退回 `rows.length`，此时「末页」不可信，
   *   调用方应保持 offset 递进式加载或用 `apiAll` 拉全。
   */
  async function apiPage(path, opts = {}){
    const limit = Math.max(1, parseInt(opts.limit, 10) || 50);
    const offset = Math.max(0, parseInt(opts.offset, 10) || 0);
    const sep = path.indexOf("?") >= 0 ? "&" : "?";
    const { data, r } = await _request(path + sep + "limit=" + limit + "&offset=" + offset);
    const h = r.headers.get("X-Total-Count");
    const rows = Array.isArray(data) ? data : [];
    const total = h === null ? rows.length : (parseInt(h, 10) || 0);
    return { rows, total };
  }

  // S9 分页下的「拉全」辅助：服务端列表端点硬上限 le=500（2026-09-09 S9 分页，
  // 见 app/helpers.py 与 docs/spec_s9_pagination_2026-09-09.md）⇒ 单次请求最多
  // 带回 500 条。「汇总计算 / 下拉数据源 / 审计留痕」等**全量消费**场景若只拉
  // 一页，超出部分被**静默丢弃**（2026-10-18 R-0198 实测三类症状：整笔请款弹窗
  // 「未请款金额」虚高致提交必被后端拒且数字对不上、「对应请款」下拉老期数消失、
  // 计价留痕缺行）。本函数按 offset 循环拉到不足一页为止，调用方无需关心分页。
  // ⚠️ 仅用于「单合同/单对象下的有界集合」；全局大表请走分页控件，不要拉全。
  async function apiAll(path, pageSz){
    pageSz = pageSz || 500;
    let all = [];
    let offset = 0;
    for(;;){
      const sep = path.indexOf("?") >= 0 ? "&" : "?";
      const batch = (await api(`${path}${sep}limit=${pageSz}&offset=${offset}`)) || [];
      all = all.concat(batch);
      if(batch.length < pageSz) break;   // 不足一页 = 已到末尾
      offset += pageSz;
      // 防御：服务端异常（如 offset 失效仍恒返满页）时避免死循环；50 万条兜底
      if(offset >= pageSz * 1000){ global.toast("数据量过大，已加载前 " + all.length + " 条"); break; }
    }
    return all;
  }

  // 上传文件（multipart/form-data），fieldName 为后端 UploadFile 参数名
  async function apiFile(path, file, fieldName = "file", extra = null){
    const A = global.A;
    const url = A.base + path;
    const headers = {};
    if(A.token) headers["Authorization"] = "Bearer " + A.token;
    const fd = new FormData();
    fd.append(fieldName, file);
    if(extra){ for(const k in extra){ if(extra[k] !== null && extra[k] !== undefined) fd.append(k, extra[k]); } }
    const r = await fetch(url, { method:"POST", headers, body: fd, signal: AbortSignal.timeout(UPLOAD_TIMEOUT_MS) })
      .catch(e => { throw _netErr(e, true); });   // 上传恒挂死线 ⇒ AbortError 必为超时
    if(r.status === 401){ global.toast("登录已失效，请重新登录"); global.logout(); throw new Error("401"); }
    // 同 `_request`：响应体读取也受 signal 约束，超时不能被吞成「空数据成功」。
    let data = null;
    try{ data = await r.json(); }
    catch(e){ if(e && (e.name === "TimeoutError" || e.name === "AbortError")) throw _netErr(e, true); }
    if(!r.ok){
      const d = data && (data.detail); const msg = d ? _detailText(d) : ("HTTP " + r.status);
      // ⚠️ **把状态码挂到错误上**（2026-09-26）：调用方要区分「403 无权限」与「其它失败」
      //    —— 前者该给一条"你缺什么权限"的可见提示，后者才是"加载失败"。
      //    只靠 `e.message` 字面匹配是脆的（后端文案一改就静默失效）。
      //    既有 catch 分支不读 `status` ⇒ 本改动对它们是 no-op。
      const err = new Error(msg);
      err.status = r.status;
      err.raw = data;
      throw err;
    }
    return data;
  }

  // 暴露到 window，保证老内联代码零回归
  global.up = up;
  global.renewMediaToken = renewMediaToken;
  global.api = api;
  global.apiPage = apiPage;
  global.apiAll = apiAll;
  global.apiFile = apiFile;
})(window);
