(function (global) {
  'use strict';
function onMaterialFilesSelected(input){
  const files=Array.from(input.files||[]);
  window.__mPendingAdd=(window.__mPendingAdd||[]).concat(files);
  input.value="";
  renderMaterialAttachments();
}
function removeExistingAtt(id){
  window.__mPendingRemove=(window.__mPendingRemove||[]).concat([id]);
  renderMaterialAttachments();
}
function removeNewAtt(idx){
  window.__mPendingAdd=(window.__mPendingAdd||[]).filter((_,i)=>i!==idx);
  renderMaterialAttachments();
}
function renderMaterialAttachments(){
  const zone=$("#m_attach_zone"); if(!zone) return;
  const existing=(window.__mExistingAtts||[]).filter(a=>!(window.__mPendingRemove||[]).includes(a.id));
  let h="";
  existing.forEach(a=>{
    const isImg=(a.mime_type&&a.mime_type.startsWith("image/"))||/\.(png|jpe?g|gif|webp|bmp)$/i.test(a.storage_key);
    const thumb=isImg?`<img src="${up(esc(a.url))}" class="att-thumb">`:`<span class="pill">${esc(a.original_name||'文件')}</span>`;
    h+=`<div class="d-flex u-aic u-g8 mv6h u-p6 u-be u-r8">
      ${thumb}
      <a href="${up(esc(a.url))}" target="_blank" class="u-fs12 fx1 u-ellip">${esc(a.original_name||a.storage_key)}</a>
      <button class="ghost sm" data-act="Attach.removeExistingAtt" data-args="${escA(JSON.stringify([(a.id)]))}">删除</button>
    </div>`;
  });
  (window.__mPendingAdd||[]).forEach((f,idx)=>{
    const isImg=(f.type&&f.type.startsWith("image/"))||/\.(png|jpe?g|gif|webp|bmp)$/i.test(f.name);
    const tag=isImg?`<span class="pill">图片</span>`:`<span class="pill">${esc(f.name)}</span>`;
    h+=`<div class="d-flex u-aic u-g8 att-row">
      ${tag}
      <span class="u-fs12 fx1 u-ellip">${esc(f.name)}</span>
      <button class="ghost sm" data-act="Attach.removeNewAtt" data-args="${escA(JSON.stringify([(idx)]))}">移除</button>
    </div>`;
  });
  if(!existing.length && !(window.__mPendingAdd||[]).length){
    h=`<div class="muted u-fs12">暂无附件</div>`;
  }
  zone.innerHTML=h;
}

function onShipFilesSelected(input){
  const files=Array.from(input.files||[]);
  window.__shipPendingAdd=(window.__shipPendingAdd||[]).concat(files);
  input.value="";
  renderShipAttachments();
}
function removeShipAtt(idx){
  window.__shipPendingAdd=(window.__shipPendingAdd||[]).filter((_,i)=>i!==idx);
  renderShipAttachments();
}
function renderShipAttachments(){
  const zone=$("#s_attach_zone"); if(!zone) return;
  const files=window.__shipPendingAdd||[];
  if(!files.length){ zone.innerHTML=`<div class="muted u-fs12">暂无附件</div>`; return; }
  zone.innerHTML=files.map((f,idx)=>{
    const isImg=(f.type&&f.type.startsWith("image/"))||/\.(png|jpe?g|gif|webp|bmp)$/i.test(f.name);
    const tag=isImg?`<span class="pill">图片</span>`:`<span class="pill">${esc(f.name)}</span>`;
    return `<div class="d-flex u-aic u-g8 att-row">
      ${tag}
      <span class="u-fs12 fx1 u-ellip">${esc(f.name)}</span>
      <button class="ghost sm" data-act="Attach.removeShipAtt" data-args="${escA(JSON.stringify([(idx)]))}">移除</button>
    </div>`;
  }).join("");
}

// 采购到货附件：与供货到货附件（ship）同款的多选 + 列表管理
function onArrFilesSelected(input){
  const files=Array.from(input.files||[]);
  window.__arrPendingAdd=(window.__arrPendingAdd||[]).concat(files);
  input.value="";
  renderArrAttachments();
}
function removeArrAtt(idx){
  window.__arrPendingAdd=(window.__arrPendingAdd||[]).filter((_,i)=>i!==idx);
  renderArrAttachments();
}
function renderArrAttachments(){
  const zone=$("#ar_attach_zone"); if(!zone) return;
  const files=window.__arrPendingAdd||[];
  if(!files.length){ zone.innerHTML=`<div class="muted u-fs12">暂无附件</div>`; return; }
  zone.innerHTML=files.map((f,idx)=>{
    const isImg=(f.type&&f.type.startsWith("image/"))||/\.(png|jpe?g|gif|webp|bmp)$/i.test(f.name);
    const tag=isImg?`<span class="pill">图片</span>`:`<span class="pill">${esc(f.name)}</span>`;
    return `<div class="d-flex u-aic u-g8 att-row">
      ${tag}
      <span class="u-fs12 fx1 u-ellip">${esc(f.name)}</span>
      <button class="ghost sm" data-act="Attach.removeArrAtt" data-args="${escA(JSON.stringify([(idx)]))}">移除</button>
    </div>`;
  }).join("");
}

// 业务记录附件：查看 / 编辑（增删）通用弹窗。
// ownerType ∈ {supply_shipment, purchase_arrival, supply_transfer, purchase_signoff}
// （supply_transfer/purchase_signoff 于 2026-10-17 随移交/签收附件列新增；
//  上传即自动归档进资料库「业务附件」来源树，见后端 D-17 / archive_tags.py）
const _ATT_OWNER_META = {
  supply_shipment:  { title: "供货到货", writePerm: "supply:write" },
  purchase_arrival: { title: "采购到货", writePerm: "purchase:write" },
  supply_transfer:  { title: "供货移交", writePerm: "supply:write" },
  purchase_signoff: { title: "采购签收", writePerm: "purchase:write" },
};
async function viewArrivalAttachments(ownerType, ownerId, cid, canWrite){
  const meta = _ATT_OWNER_META[ownerType] || { title: "记录", writePerm: "supply:write" };
  // F6-06：写入口 = 全局码 ∧ 合同级 can_write（后端另按合同 ACL 拦；调用方传合同 can_write）
  const canEdit = hasPerm(meta.writePerm) && canWrite !== false;
  window._arrivalAttOwner = {ownerType, ownerId, cid, canEdit};
  const render = async ()=>{
    const atts = window._arrivalAtts || [];
    let h=`<div class="sec-title">${meta.title}附件</div>`;
    if(window._arrivalAttsErr){
      h+=`<div class="err u-mt8">附件列表加载失败：${esc(window._arrivalAttsErr)}</div>`;
    } else if(!atts.length){ h+=`<div class="muted u-my8">暂无附件</div>`; }
    else{
      h+=atts.map(a=>{
        const isImg=(a.mime_type&&a.mime_type.startsWith("image/"))||/\.(png|jpe?g|gif|webp|bmp)$/i.test(a.storage_key);
        const thumb=isImg?`<img src="${up(esc(a.url))}" class="att-thumb">`:`<span class="pill">${esc(a.original_name||'文件')}</span>`;
        return `<div class="d-flex u-aic u-g8 mv6h u-p6 u-be u-r8">
          ${thumb}
          <a href="${up(esc(a.url))}" target="_blank" class="u-fs12 fx1 u-ellip">${esc(a.original_name||a.storage_key)}</a>
          ${canEdit?`<button class="ghost sm" data-act="Attach.delArrivalAtt" data-args="${escA(JSON.stringify([(a.id)]))}">删除</button>`:""}
        </div>`;
      }).join("");
    }
    if(canEdit){
      h+=`<label class="u-mt10">添加附件（图片 / PDF，可多选）</label>
      <input type="file" id="att_add_files" multiple accept="image/*,.pdf" data-act="Attach.onArrivalAttAdd" data-ev="change" data-args="[&quot;$el&quot;]">
      <div id="att_add_zone" class="muted u-fs12 u-mt6"></div>`;
    }
    h+=`<div id="att_view_err" class="err"></div><button class="u-mt14" data-act="closeModal">关闭</button>`;
    openModal(h);
  };
  window.__renderArrivalAtts = render;
  // F6-06：列表 apiAll 拉全 + 失败显式记录（此前 catch 吞错显示「暂无附件」）
  window._arrivalAtts = []; window._arrivalAttsErr = "";
  try{ window._arrivalAtts = await apiAll(`/attachments?owner_type=${ownerType}&owner_id=${ownerId}`); }
  catch(e){ window._arrivalAttsErr = (e && e.message) || "加载失败"; }
  await render();
}
async function delArrivalAtt(attId){
  // P2：删除附件属不可逆操作，加确认弹窗（与 delPayMatch 等删除入口一致）
  const ok=await confirmDialog("确认删除该附件？删除后不可恢复。");
  if(!ok) return;
  try{
    await api(`/attachments/${attId}`,{method:"DELETE"});
    const o=window._arrivalAttOwner;
    window._arrivalAtts = await apiAll(`/attachments?owner_type=${o.ownerType}&owner_id=${o.ownerId}`);
    window._arrivalAttsErr = "";
    if(window.__renderArrivalAtts) await window.__renderArrivalAtts();
  }catch(e){ const el=$("#att_view_err"); if(el) el.textContent=e.message; }
}
async function onArrivalAttAdd(input){
  const o=window._arrivalAttOwner;
  const files=Array.from(input.files||[]);
  if(!files.length) return;
  const zone=$("#att_add_zone"); if(zone) zone.textContent=`正在上传 ${files.length} 个文件…`;
  // F6-06：逐文件容错 —— 成功的立即落库并刷新列表，失败的保留列出；用户重选仅失败项续传（不重复传已成功的）。
  const batchId = global.newBatchId();   // 一次选多个文件 = 一个批次（2026-12-17）
  const failed = [];
  let okCount = 0;
  for(const f of files){
    const cat=((f.type&&f.type.startsWith("image/"))||/\.(png|jpe?g|gif|webp|bmp)$/i.test(f.name))?"photo":"doc";
    try{
      await apiFile(`/attachments?owner_type=${o.ownerType}&owner_id=${o.ownerId}&category=${cat}&batch_id=${encodeURIComponent(batchId)}`, f, "files");
      okCount++;
    }catch(e){ failed.push((f.name || "文件") + "：" + ((e && e.message) || e)); }
  }
  input.value="";   // 清空选择框：重试时只选失败文件即可
  if(okCount){
    try{
      window._arrivalAtts = await apiAll(`/attachments?owner_type=${o.ownerType}&owner_id=${o.ownerId}`);
      window._arrivalAttsErr = "";
    }catch(_){ /* 列表刷新失败不掩盖上传结果 */ }
    if(window.__renderArrivalAtts) await window.__renderArrivalAtts();
    // 供货到货新增附件时，同步到联动生成的采购到货
    if(o.ownerType==="supply_shipment" && o.cid){
      try{ await api(`/supply-contracts/${o.cid}/shipments/${o.ownerId}/sync-purchase-attachments`,{method:"POST"}); }
      catch(_){ /* 同步失败不影响本次上传 */ }
    }
  }
  if(failed.length){
    const el=$("#att_view_err");
    if(el) el.textContent=`已成功 ${okCount} 个；${failed.length} 个失败（请重新选择失败文件续传）：${failed.join("；")}`;
  } else if(zone){ zone.textContent=""; }
}

  global.Attach = {
    onMaterialFilesSelected,
    removeExistingAtt,
    removeNewAtt,
    renderMaterialAttachments,
    onShipFilesSelected,
    removeShipAtt,
    renderShipAttachments,
    onArrFilesSelected,
    removeArrAtt,
    renderArrAttachments,
    viewArrivalAttachments,
    delArrivalAtt,
    onArrivalAttAdd
  };
})(window);
