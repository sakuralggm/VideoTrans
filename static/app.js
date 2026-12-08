"use strict";
const $ = id => document.getElementById(id);
const activeStages = new Set(["queued", "hashing", "extracting", "preparing", "uploading", "submitting", "recognizing", "downloading"]);
let token = "", tasks = [], selectedId = null, filter = "all", keyConfigured = false, outputFollowsVideo = true;
let probeTimer, toastTimer, pollBusy = false;
let rememberLoaded = false, remembered = false;
let selectedPaths = [], selectedInfo = [], concurrencyLoaded = false, lastCachePoll = 0;
let cacheEntries = [];
const historyRows = new Map();
let historySelectedId=null, historyDetailRoot=null, historyReturnFocus=null, historyExpanded=false;
const submissionCards = new Map();
const SUBMISSION_STORAGE = "videotrans.submissions.v1";
let savedSubmissions = loadSubmissions(), submissionGroups = [], currentSubmissionId = "", submissionFilter = "all", submissionsInitialized = false;
const escapeHtml = text => String(text ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
function bytes(value) { if (!Number.isFinite(value)) return "—"; return value >= 1024 ** 3 ? (value / 1024 ** 3).toFixed(2) + " GiB" : (value / 1024 ** 2).toFixed(2) + " MiB"; }
function duration(value) { if (!Number.isFinite(value)) return "—"; const sec = Math.floor(value); return (sec >= 3600 ? Math.floor(sec / 3600) + ":" : "") + String(Math.floor(sec / 60) % 60).padStart(2,"0") + ":" + String(sec % 60).padStart(2,"0"); }
function timestamp(value) { return new Date(value * 1000).toLocaleTimeString("zh-CN", {hour12:false}); }
function toast(message, error=false) { clearTimeout(toastTimer); $("toast").textContent = message; $("toast").className = "toast" + (error ? " error" : ""); $("toast").hidden = false; if ($("settingsDialog").open) { $("settingsMessage").textContent=message; $("settingsMessage").className="settings-message"+(error ? " error" : ""); $("settingsMessage").hidden=false; } toastTimer = setTimeout(() => $("toast").hidden = true, 5000); }
async function api(path, body) {
  const opts = body === undefined ? {} : {method:"POST", headers:{"Content-Type":"application/json", "X-VideoTrans-Token":token}, body:JSON.stringify(body)};
  let response;
  try { response = await fetch(path, opts); } catch { throw new Error("本地服务连接中断，请重新启动 VideoTrans。"); }
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "请求未完成，请重试。");
  return data;
}
function syncKey() { $("keyStatus").textContent = keyConfigured ? (remembered ? "已加密保存" : "本次运行已设置") : "未设置"; $("keyStatus").classList.toggle("ready", keyConfigured); $("configurationStatus").textContent=keyConfigured ? (remembered ? "凭证已配置 · 已在本机记住" : "凭证已配置 · 本次运行有效") : "凭证未设置 · 请先完成接入设置"; $("forgetKey").disabled = !keyConfigured && !remembered; const chosen=$("rememberKey").checked; $("credentialHint").textContent = chosen !== remembered ? (chosen ? "应用凭证或开始任务时加密保存" : "点击应用凭证，删除已保存的凭证") : remembered ? "重启后自动读取，仅当前 Windows 账户可解密" : "未勾选时，仅在内存中使用"; }
function openSettings() {
  $("settingsMessage").hidden=true;
  if (!$("settingsDialog").open) $("settingsDialog").showModal();
  document.body.classList.add("settings-open");
}
async function applyKey() {
  const key = $("apiKey").value.trim();
  if (!key && !keyConfigured) throw new Error("请先输入 MediaKit API Key。");
  const remember = $("rememberKey").checked;
  if (!key && remember === remembered) return;
  await api("/api/key", {api_key:key, remember});
  $("apiKey").value = ""; $("apiKey").type = "password"; keyConfigured = true; remembered = remember; syncKey();
}
async function probe() {
  const video = $("videoPath").value.trim();
  if (!video) return;
  try {
    const info = await api("/api/probe", {video});
    if (video !== $("videoPath").value.trim()) return;
    $("videoName").textContent = info.name;
    $("videoMeta").textContent = `${duration(info.duration_seconds)}  ·  ${bytes(info.size_bytes)}  ·  ${info.audio_tracks} 条音轨`;
    if (outputFollowsVideo) $("outputPath").value = info.default_output;
    $("fileZone").classList.add("has-file");
    $("formError").hidden = true;
  } catch (error) {
    $("videoName").textContent = "请检查视频路径";
    $("videoMeta").textContent = error.message;
  }
}
function selectionLayout() {
  const batch = selectedPaths.length > 1;
  $("batchSelection").hidden = !batch;
  $("videoPath").hidden = batch;
  $("singleOutput").hidden = batch;
  $("batchOutput").hidden = !batch;
  $("outputLabel").textContent = batch ? "批量字幕保存位置" : "字幕保存位置";
  $("batchSummary").textContent = `已选择 ${selectedPaths.length} 个视频`;
  if (batch) {
    $("videoName").textContent = `已选择 ${selectedPaths.length} 个视频`;
    const valid = selectedInfo.filter(i => !i.error);
    $("videoMeta").textContent = `${bytes(valid.reduce((s,i) => s + (i.size_bytes || 0),0))} · 共 ${duration(valid.reduce((s,i) => s + (i.duration_seconds || 0),0))}`;
    $("selectedVideos").innerHTML = selectedPaths.map((path,index) => { const info = selectedInfo.find(i => i.video === path) || {}; const name = info.name || path.split(/[\\/]/).pop(); return `<div class="selected-video ${info.error ? "invalid" : ""}"><div><strong title="${escapeHtml(path)}">${escapeHtml(name)}</strong><small>${escapeHtml(info.error || (info.duration_seconds ? duration(info.duration_seconds) + " · " + bytes(info.size_bytes) : path))}</small></div><button type="button" data-remove="${index}" aria-label="移除 ${escapeHtml(name)}">移除</button></div>`; }).join("");
  }
  $("startTask").innerHTML = '<svg viewBox="0 0 24 24"><path d="m9 5 11 7-11 7z"/></svg>' + (batch ? `将 ${selectedPaths.length} 个视频加入队列` : "开始生成字幕");
}
async function setSelection(paths) {
  const candidatePaths = [...new Set(paths)];
  if (candidatePaths.length > 100) throw new Error("每批最多选择 100 个视频，请分批添加。");
  selectedPaths = candidatePaths; selectedInfo = [];
  if (selectedPaths.length === 1) {
    $("videoPath").value=selectedPaths[0]; outputFollowsVideo=true; selectionLayout(); await probe(); return;
  }
  if (!selectedPaths.length) { $("videoPath").value=""; if (outputFollowsVideo) $("outputPath").value=""; $("videoName").textContent="选择要识别的视频"; $("videoMeta").textContent="支持多选，最多 100 个视频 / 批"; $("fileZone").classList.remove("has-file"); selectionLayout(); return; }
  selectionLayout();
  const response = await api("/api/probe-batch", {videos:selectedPaths});
  selectedInfo=response.videos; selectedPaths=response.videos.map(info => info.video); selectionLayout();
}
async function browse(kind, button) {
  button.disabled = true; const old = button.textContent; button.textContent = "选择窗口已打开";
  try {
    const result = await api("/api/pick", {kind, initial:$(kind === "video" ? "videoPath" : kind === "directory" ? "batchOutputDir" : "outputPath").value});
    if (result.path) {
      if (kind === "video") { await setSelection(result.paths || [result.path]); }
      else if (kind === "directory") { $("batchOutputDir").value=result.path; }
      else { outputFollowsVideo = false; $("outputPath").value = result.path; }
    }
  } catch(error) { toast(error.message, true); }
  finally { button.disabled = false; button.textContent = old; }
}
function stageClass(task) { return activeStages.has(task.stage) ? "active" : task.stage; }
function buildSubmissionGroups(taskRows, records) {
  const groups=new Map(), assigned=new Set(), known=new Set(taskRows.map(t => t.id));
  for (const record of records) {
    const ids=record.task_ids.filter(id => known.has(id));
    if (!ids.length && record.task_ids.length) continue;
    groups.set(record.id,{...record,task_ids:ids,source:"recorded"});
    ids.forEach(id => assigned.add(id));
  }
  for (const task of taskRows) if (task.batch_id && !assigned.has(task.id)) {
    if (!groups.has(task.batch_id)) groups.set(task.batch_id,{id:task.batch_id,submitted_at:task.batch_submitted_at || task.created_at,task_ids:[],skipped:[],source:"recorded"});
    groups.get(task.batch_id).task_ids.push(task.id); assigned.add(task.id);
  }
  // Legacy records have no batch ID: keep this explicitly labelled as an estimate.
  const legacy=taskRows.filter(task => !assigned.has(task.id)).sort((a,b) => a.created_at-b.created_at);
  let group=null, previous=0;
  for (const task of legacy) {
    if (!group || task.created_at-previous>2 || group.task_ids.length>=100) {
      group={id:"legacy-"+task.id,submitted_at:task.created_at,task_ids:[],skipped:[],source:"estimated"};
      groups.set(group.id,group);
    }
    group.task_ids.push(task.id); previous=task.created_at;
  }
  return [...groups.values()].sort((a,b) => b.submitted_at-a.submitted_at);
}
function loadSubmissions() {
  try {
    const rows=JSON.parse(localStorage.getItem(SUBMISSION_STORAGE) || "[]");
    return Array.isArray(rows) ? rows.filter(row => row && typeof row.id==="string" && Number.isFinite(row.submitted_at) && Array.isArray(row.task_ids) && row.task_ids.every(id => typeof id==="string") && Array.isArray(row.skipped)) : [];
  } catch { return []; }
}
function rememberSubmission(id, submittedAt, created, skipped=[]) {
  const previous=savedSubmissions.find(row => row.id===id);
  const record={id,submitted_at:submittedAt,task_ids:[...new Set([...(previous?.task_ids || []),...created.map(task => task.id)])],skipped};
  savedSubmissions=[record,...savedSubmissions.filter(row => row.id!==id)];
  try { localStorage.setItem(SUBMISSION_STORAGE,JSON.stringify(savedSubmissions)); }
  catch { toast("浏览器未能保存提交批次；请保持本页面打开。",true); }
  currentSubmissionId=id; submissionFilter="all";
}
function updateSubmissionGroups() {
  const previousCurrent=currentSubmissionId;
  const previousLatest=submissionGroups[0]?.id;
  const shouldFollow=!currentSubmissionId || currentSubmissionId===previousLatest;
  submissionGroups=buildSubmissionGroups(tasks,savedSubmissions);
  if (shouldFollow || !submissionGroups.some(group => group.id===currentSubmissionId)) currentSubmissionId=submissionGroups[0]?.id || "";
  if ((!submissionsInitialized || previousCurrent!==currentSubmissionId) && submissionGroups.length) {
    const group=submissionGroups.find(item => item.id===currentSubmissionId);
    const scoped=tasks.filter(task => group.task_ids.includes(task.id));
    selectedId=(scoped.find(task => activeStages.has(task.stage) && task.stage!=="queued") || scoped.find(task => activeStages.has(task.stage)) || scoped[0])?.id || selectedId;
    submissionsInitialized=true;
  }
}
function renderSubmission() {
  const select=$("submissionSelect");
  const options=submissionGroups.map(group => `<option value="${escapeHtml(group.id)}">${escapeHtml(new Date(group.submitted_at*1000).toLocaleString("zh-CN",{hour12:false}))} · ${group.task_ids.length} 个任务${group.source==="estimated" ? "（时间分组）" : ""}</option>`).join("") || '<option value="">暂无提交记录</option>';
  if (select.renderedMarkup!==options) { select.innerHTML=options; select.renderedMarkup=options; }
  select.value=currentSubmissionId; select.disabled=!submissionGroups.length;
  const group=submissionGroups.find(item => item.id===currentSubmissionId);
  const ids=new Set(group?.task_ids || []), scoped=tasks.filter(task => ids.has(task.id));
  const counts={all:scoped.length,completed:0,failed:0,running:0,queued:0,paused:0};
  scoped.forEach(task => { const key=activeStages.has(task.stage) && task.stage!=="queued" ? "running" : task.stage; if (key in counts) counts[key]++; });
  $("submissionCount").textContent=scoped.length;
  const ended=counts.completed+counts.failed;
  $("submissionSummary").textContent=group ? `本批 ${scoped.length} 个任务 · 已结束 ${ended}/${scoped.length}` : "还没有提交任务";
  $("submissionProgress").setAttribute("aria-valuemax",String(scoped.length || 1));
  $("submissionProgress").setAttribute("aria-valuenow",String(ended));
  $("submissionSuccess").style.width=(counts.completed/(scoped.length || 1)*100)+"%";
  $("submissionFailed").style.width=(counts.failed/(scoped.length || 1)*100)+"%";
  document.querySelectorAll("[data-submission-filter]").forEach(button => {
    const key=button.dataset.submissionFilter;
    button.querySelector("strong").textContent=counts[key];
    button.classList.toggle("has-failures",key==="failed" && counts.failed>0);
    button.classList.toggle("selected",key===submissionFilter); button.setAttribute("aria-pressed",String(key===submissionFilter));
  });
  const query=$("submissionSearch").value.trim().toLocaleLowerCase();
  const rows=scoped.filter(task =>
    (submissionFilter==="all" || (submissionFilter==="running" ? activeStages.has(task.stage) && task.stage!=="queued" : task.stage===submissionFilter))
    && task.name.toLocaleLowerCase().includes(query));
  $("submissionShown").textContent=`显示 ${rows.length} / ${scoped.length}`;
  const rank=task => task.stage==="failed" ? 0 : activeStages.has(task.stage) ? (task.stage==="queued" ? 2 : 1) : task.stage==="paused" ? 3 : 4;
  rows.sort((a,b) => rank(a)-rank(b) || a.created_at-b.created_at);
  renderTaskCards("submissionList",submissionCards,rows);
  $("emptySubmission").hidden=rows.length>0;
  $("emptySubmission").querySelector("span").textContent=!group ? "还没有提交任务" : query ? "当前筛选下没有匹配的视频" : submissionFilter==="failed" ? "本批没有失败任务" : "本批没有此状态的任务";
  $("emptySubmission").querySelector("small").textContent=!group ? "每次点击开始，会创建独立的提交批次。" : query ? "请调整视频名称或状态筛选，或清空搜索框。" : "仅统计所选批次，历史任务不会混入。";
  const skipped=group?.skipped || [];
  $("submissionSkipped").hidden=!skipped.length;
  $("submissionSkippedCount").textContent=`本次另有 ${skipped.length} 个视频被跳过（未创建识别任务）`;
  $("submissionSkippedList").innerHTML=skipped.map(item => `<li>${escapeHtml(item.video?.split(/[\\/]/).pop() || "视频")}：${escapeHtml(item.reason)}</li>`).join("");
}
function compactProgress(task) {
  const percentage = (value,total) => Math.floor(Math.min(100, Math.max(0, (value || 0) / (total || 1) * 100)));
  const waited = task.cloud_started_at ? `已等待 ${duration(Math.max(0, Date.now()/1000-task.cloud_started_at))}` : "正在等待云端结果";
  switch (task.stage) {
    case "hashing": { const total=task.hash_size || task.size,p=percentage(task.hash_bytes,total); return {percent:p,label:`内容校验 ${p}%`,meta:`${bytes(task.hash_bytes || 0)} / ${bytes(total)}`,kind:"hashing"}; }
    case "extracting": { const p=Math.floor(task.extract_progress || 0); return {percent:p,label:`提取原音轨 ${p}%`,meta:"仅在本机处理，不重新编码",kind:"hashing"}; }
    case "uploading": { const total=task.upload_size || task.size,p=percentage(task.bytes_uploaded,total); return {percent:p,label:`上传${task.upload_kind==="audio" ? "音频" : "视频"} ${p}%`,meta:`${bytes(task.bytes_uploaded || 0)} / ${bytes(total)}${task.rate ? " · " + bytes(task.rate) + "/s" : ""}`,kind:"uploading"}; }
    case "queued": return {percent:0,label:"等待处理",meta:"等待可用处理名额",kind:"queued"};
    case "recognizing": return {percent:null,label:"云端识别中",meta:waited+(task.cache_reused ? " · 已复用上传" : ""),kind:"indeterminate"};
    case "completed": return {percent:100,label:`已保存 ${task.cue_count || 0} 条字幕`,meta:"字幕已保存到本地",kind:"completed"};
    case "paused": return {percent:null,label:"已暂停本地处理",meta:task.task_id && !task.cloud_finished ? "已提交的云端任务可能仍在运行" : "可继续原任务",kind:"paused"};
    case "failed": return {percent:null,label:"任务失败",meta:task.detail || "点击查看失败原因",kind:"failed"};
    default: return {percent:null,label:task.stage_label || "处理中",meta:task.stage === "downloading" ? "下载并校验字幕" : task.stage === "submitting" ? "正在提交识别请求" : "正在申请上传地址",kind:"indeterminate"};
  }
}
function renderTaskCards(listId,cards,rows) {
  const list=$(listId), visible=new Set(rows.map(t => t.id));
  for (const [id,card] of cards) if (!visible.has(id)) { card.remove(); cards.delete(id); }
  rows.forEach((task,index) => {
    const progress=compactProgress(task);
    let card=cards.get(task.id);
    if (!card) {
      card=document.createElement("button"); card.type="button"; card.dataset.taskId=task.id;
      cards.set(task.id,card);
    }
    card.className="queue-task"+(task.id===selectedId ? " is-selected" : "");
    card.dataset.stage=task.stage;
    card.setAttribute("aria-pressed",String(task.id===selectedId));
    card.setAttribute("aria-label",`${task.name}，${progress.label}，查看详情`);
    const html=`<span class="queue-task-top"><strong title="${escapeHtml(task.video)}">${escapeHtml(task.name)}</strong><span class="badge ${stageClass(task)}">${escapeHtml(task.stage_label)}</span></span><span class="queue-task-meta">${duration(task.duration)} · ${bytes(task.size)}<span>${task.id===selectedId ? "正在查看" : "查看详情 →"}</span></span><span class="queue-task-status"><span>${escapeHtml(progress.label)}</span>${progress.percent!==null ? `<strong>${progress.percent}%</strong>` : ""}</span><span class="queue-progress ${progress.kind}" role="progressbar" aria-label="${escapeHtml(task.name)}：${escapeHtml(progress.label)}" aria-valuemin="0" aria-valuemax="100" ${progress.percent!==null ? `aria-valuenow="${progress.percent}"` : `aria-valuetext="${escapeHtml(progress.label)}"`}><span></span></span><span class="queue-task-note" title="${escapeHtml(progress.meta)}">${escapeHtml(progress.meta)}</span>`;
    if (card.renderedMarkup!==html) { card.innerHTML=html; card.renderedMarkup=html; }
    card.querySelector(".queue-progress>span").style.width=(progress.percent ?? (progress.kind==="indeterminate" ? 36 : 0))+"%";
    if (list.children[index]!==card) list.insertBefore(card,list.children[index] || null);
  });
}
let detailReturnFocus=null;
function selectTask(id,showDetails=false) {
  const group=submissionGroups.find(item => item.id===currentSubmissionId);
  if (!group?.task_ids.includes(id)) return;
  selectedId=id; updateProgress(); renderSubmission(); renderHistory();
  if (showDetails && window.matchMedia("(max-width: 1100px)").matches) {
    detailReturnFocus=document.activeElement;
    document.body.classList.add("details-open"); $("detailBackdrop").hidden=false;
    $("taskDetails").setAttribute("role","dialog"); $("taskDetails").setAttribute("aria-modal","true");
    $("closeDetails").focus({preventScroll:true});
  }
}
function closeTaskDetails() {
  document.body.classList.remove("details-open"); $("detailBackdrop").hidden=true;
  $("taskDetails").removeAttribute("role"); $("taskDetails").removeAttribute("aria-modal");
  if (detailReturnFocus?.isConnected) detailReturnFocus.focus({preventScroll:true});
}
function initializeHistoryDetails() {
  const source=$("taskDetails");
  source.querySelectorAll("[id]").forEach(element => element.dataset.detailField=element.id);
  historyDetailRoot=source.cloneNode(true);
  historyDetailRoot.id="history-taskDetails";
  historyDetailRoot.querySelectorAll("[id]").forEach(element => element.id="history-"+element.id);
  historyDetailRoot.setAttribute("aria-labelledby","history-detailHeading");
  historyDetailRoot.className="card progress-card history-detail-card";
  historyDetailRoot.querySelector('[data-detail-field="detailHeading"]').textContent="历史任务详情";
  const closeButton=historyDetailRoot.querySelector('[data-detail-field="closeDetails"]');
  closeButton.setAttribute("aria-label","关闭历史任务详情"); closeButton.textContent="× 关闭详情";
  closeButton.onclick=closeHistoryDetails;
  const actions={pauseTask:"pause",resumeTask:"resume",openOutput:"open-folder"};
  for (const [field,action] of Object.entries(actions)) historyDetailRoot.querySelector(`[data-detail-field="${field}"]`).onclick=() => taskAction(action,historySelectedId);
  $("historyDetails").append(historyDetailRoot);
  $("historyDetails").addEventListener("keydown",event => { if (event.key==="Escape") { event.preventDefault(); closeHistoryDetails(); } });
}
function closeHistoryDetails() {
  const restoreFocus=$("historyDetails").contains(document.activeElement);
  historyExpanded=false;
  $("historyWorkspace").classList.remove("is-detail-open");
  $("historyDetails").inert=true;
  $("historyDetails").setAttribute("aria-hidden","true");
  renderHistory();
  const returnTarget=historyReturnFocus?.isConnected ? historyReturnFocus : historyRows.get(historySelectedId)?.querySelector('[data-action="view"]');
  if (restoreFocus && returnTarget) returnTarget.focus({preventScroll:true});
}
function openHistoryDetails(id) {
  if (!tasks.some(task => task.id===id)) return;
  const changed=historySelectedId!==id;
  historySelectedId=id;
  historyReturnFocus=document.activeElement;
  historyExpanded=true;
  updateProgress(id,historyDetailRoot);
  if (changed) historyDetailRoot.querySelector('[data-detail-field="activeProgress"]').scrollTop=0;
  $("historyDetails").inert=false;
  $("historyDetails").setAttribute("aria-hidden","false");
  $("historyWorkspace").classList.add("is-detail-open");
  renderHistory();
}
function updateProgress(taskId=selectedId,root=document.getElementById("taskDetails")) {
  const $ = field => root.querySelector(`[data-detail-field="${field}"]`);
  const task = tasks.find(t => t.id === taskId);
  $("emptyProgress").hidden = !!task; $("activeProgress").hidden = !task;
  if (!task) { $("stageBadge").textContent = "待开始"; $("stageBadge").className = "badge idle"; $("progressCaption").textContent="选择“本次提交”中的视频查看详情。"; return; }
  $("currentName").textContent = task.name;
  $("currentDetail").textContent = `${duration(task.duration)} · ${bytes(task.size)} · ${task.language === "auto" ? "自动识别" : ({"zh-CN":"中文普通话","en-US":"英语","ja-JP":"日语","yue-CN":"粤语"}[task.language])}`;
  $("stageBadge").textContent = task.stage_label;
  $("stageBadge").className = "badge " + stageClass(task);
  $("progressCaption").textContent = task.stage === "completed" ? "字幕已保存到本地。" : "实时查看当前任务状态。";
  const uploadSize=task.upload_size || task.size;
  const percent = Math.min(100, Math.max(0, (task.bytes_uploaded || 0) / uploadSize * 100));
  const track = $("progressTrack"); track.className = "progress-track";
  $("progressValue").classList.remove("text-value");
  $("progressFill").style.width = percent + "%";
  $("progressBytes").textContent = `${bytes(task.bytes_uploaded || 0)} / ${bytes(uploadSize)}`;
  $("progressRate").textContent = task.stage === "uploading" && task.rate ? bytes(task.rate) + "/s" : "";
  $("progressSub").textContent = task.upload_kind==="audio" ? "原音轨上传进度" : "视频上传进度";
  $("progressValue").innerHTML = Math.floor(percent) + "<small>%</small>";
  if (["preparing", "submitting", "recognizing", "downloading"].includes(task.stage)) {
    track.classList.add("indeterminate"); $("progressValue").classList.add("text-value");
    $("progressValue").textContent = {preparing:"准备中",submitting:"提交中",recognizing:"识别中",downloading:"保存中"}[task.stage];
    $("progressSub").textContent = task.stage === "recognizing" ? "云端未提供百分比" : task.stage_label;
    $("progressBytes").textContent = task.stage === "recognizing" ? "每 30 秒查询云端状态" : "请稍候";
    $("progressRate").textContent = task.cloud_started_at ? "已等待 " + duration(Math.max(0, Date.now()/1000-task.cloud_started_at)) : "";
  }
  if (task.stage === "queued") { $("progressSub").textContent = "等待本地任务队列"; }
  if (task.stage === "hashing") {
    const hashSize=task.hash_size || task.size;
    const hashed = Math.min(100, (task.hash_bytes || 0) / hashSize * 100);
    $("progressFill").style.width = hashed + "%";
    $("progressValue").innerHTML = Math.floor(hashed) + "<small>%</small>";
    $("progressSub").textContent = "校验文件内容";
    $("progressBytes").textContent = `${bytes(task.hash_bytes || 0)} / ${bytes(hashSize)}`;
    $("progressRate").textContent = "SHA-256";
  }
  if (task.stage === "extracting") {
    const extracted=Math.floor(task.extract_progress || 0);
    $("progressFill").style.width=extracted+"%";
    $("progressValue").innerHTML=extracted+"<small>%</small>";
    $("progressSub").textContent="本地提取原音轨";
    $("progressBytes").textContent="不重新编码，保留原音轨";
    $("progressRate").textContent="";
  }
  if (task.cache_reused && task.stage === "recognizing") $("progressBytes").textContent = "已复用上传文件 · 每 30 秒查询状态";
  if (task.stage === "completed") { track.classList.add("complete"); $("progressFill").style.width = "100%"; $("progressValue").innerHTML = "100<small>%</small>"; $("progressSub").textContent = "字幕生成完成"; $("progressBytes").textContent = `${task.cue_count} 条字幕`; $("progressRate").textContent = "UTF-8 · SRT"; }
  if (task.stage === "failed" || task.stage === "paused") { track.classList.add(task.stage); $("progressValue").classList.add("text-value"); $("progressValue").textContent = task.stage_label; $("progressSub").textContent = task.cloud_failed ? "云端任务已失败" : "任务记录已保留"; }
  const step = task.stage === "completed" ? 3 : task.stage === "downloading" ? 2 : (task.task_id || task.stage === "submitting" || task.stage === "recognizing") ? 1 : 0;
  root.querySelectorAll(".steps li").forEach((li,i) => { li.classList.toggle("done", i < step); li.classList.toggle("current", i === step && activeStages.has(task.stage)); });
  const uploadStep=root.querySelector('.steps li[data-step="upload"]');
  uploadStep.querySelector("strong").textContent=task.stage==="extracting" ? "提取音轨" : task.upload_kind==="audio" ? "上传音频" : "上传视频";
  uploadStep.querySelector("small").textContent=task.stage==="extracting" ? "在本机处理" : task.upload_kind==="audio" ? "原音轨直接上传" : "本地文件直接上传";
  $("taskMessage").textContent = task.stage === "completed" ? task.output : task.detail;
  $("taskMessage").className = "task-message" + (task.stage === "failed" ? " error" : task.stage === "completed" ? " success" : "");
  $("uploadCredentialHelp").hidden = !(task.stage === "failed" && !task.task_id && !task.bytes_uploaded && (task.error_code === "AccessDenied" || String(task.error || "").includes("AccessDenied")) && (task.error_stage === "/tools-sync/request-media-upload-url" || (task.logs || []).some(entry => entry.text.includes("申请官方上传地址"))));
  $("pauseTask").hidden = !activeStages.has(task.stage);
  $("resumeTask").hidden = !["paused","failed"].includes(task.stage) || task.cloud_failed;
  $("openOutput").hidden = task.stage !== "completed";
  $("downloadOutput").hidden = !task.output_exists;
  $("downloadOutput").href = "/api/download/" + task.id;
  $("elapsedLabel").textContent = task.started_at ? "用时 " + duration(Math.max(0,(task.finished_at || Date.now()/1000)-task.started_at)) : "";
  const activityLog = $("activityLog");
  const logMarkup = (task.logs || []).map(entry => `<div class="log-line ${escapeHtml(entry.level)}"><time>${timestamp(entry.time)}</time><span>${escapeHtml(entry.text)}</span></div>`).join("");
  const changedTask = activityLog.dataset.taskId !== task.id;
  if (changedTask || activityLog.innerHTML !== logMarkup) {
    const previousTop = changedTask ? 0 : activityLog.scrollTop;
    activityLog.innerHTML = logMarkup;
    activityLog.dataset.taskId = task.id;
    activityLog.scrollTop = previousTop;
  }
}
function renderHistory() {
  const query=$("historySearch").value.trim().toLocaleLowerCase();
  const rows = tasks.filter(t => (!query || t.name.toLocaleLowerCase().includes(query)) && (filter === "all" || (filter === "active" ? activeStages.has(t.stage) : t.stage === filter)));
  $("emptyHistory").hidden = rows.length > 0;
  $("emptyHistory").querySelector("span").textContent = tasks.length && !rows.length ? "没有符合筛选条件的任务" : "还没有任务记录";
  $("historyShown").textContent=`显示 ${rows.length} / ${tasks.length} 个任务`;
  const visible=new Set(rows.map(task => task.id)), body=$("historyBody");
  for (const [id,row] of historyRows) if (!visible.has(id)) { row.remove(); historyRows.delete(id); }
  rows.forEach((task,index) => {
    let row=historyRows.get(task.id);
    if (!row) { row=document.createElement("tr"); row.dataset.taskId=task.id; historyRows.set(task.id,row); }
    row.className=task.id===historySelectedId && historyExpanded ? "selected-row" : "";
    const progress=compactProgress(task);
    const markup=`<td title="${escapeHtml(task.video)}">${escapeHtml(task.name)}<small>${task.language === "auto" ? "自动识别" : escapeHtml(task.language)} · SRT</small></td><td>${duration(task.duration)}<small>${bytes(task.size)}</small></td><td><span class="badge ${stageClass(task)}">${escapeHtml(task.stage_label)}</span></td><td class="history-progress-cell"><span class="history-progress-label">${escapeHtml(progress.label)}</span><span class="queue-progress ${progress.kind}" role="progressbar" aria-label="${escapeHtml(task.name)}：${escapeHtml(progress.label)}" aria-valuemin="0" aria-valuemax="100" ${progress.percent!==null ? `aria-valuenow="${progress.percent}"` : `aria-valuetext="${escapeHtml(progress.label)}"`}><span></span></span></td><td>${new Date(task.created_at*1000).toLocaleDateString("zh-CN",{month:"2-digit",day:"2-digit"})} ${timestamp(task.created_at).slice(0,5)}</td><td><button class="row-button" data-id="${task.id}" data-action="view" aria-controls="historyDetails" aria-expanded="${historyExpanded && task.id===historySelectedId}">查看详情</button>${task.stage === "completed" ? `<button class="row-button" data-id="${task.id}" data-action="open-folder">打开位置</button>` : ["paused","failed"].includes(task.stage) && !task.cloud_failed ? `<button class="row-button" data-id="${task.id}" data-action="resume">继续</button>` : ""}</td>`;
    if (row.renderedMarkup!==markup) {
      const focused=row.contains(document.activeElement) ? document.activeElement.dataset.action : null;
      row.innerHTML=markup; row.renderedMarkup=markup;
      if (focused) row.querySelector(`[data-action="${focused}"]`)?.focus({preventScroll:true});
    }
    row.querySelector(".queue-progress>span").style.width=(progress.percent ?? (progress.kind==="indeterminate" ? 36 : 0))+"%";
    if (body.children[index]!==row) body.insertBefore(row,body.children[index] || null);
  });
}
function render(snapshot) {
  $("audioToolHint").textContent=snapshot.audio_extraction_available===undefined
    ? "此选项需更新后端后生效，当前运行中的任务保持原流程。请等任务结束后再重启服务。"
    : snapshot.audio_extraction_available
    ? "不重新编码；上传成功后删除临时音频，失败或暂停时保留以便重试。不兼容时上传原视频。"
    : "未检测到 FFmpeg 与 ffprobe，暂时上传原视频。可放入软件的 tools/ffmpeg 目录后再试。";
  tasks = snapshot.tasks; keyConfigured = snapshot.key_configured; remembered = snapshot.key_remembered; if (!rememberLoaded) { $("rememberKey").checked=remembered; rememberLoaded=true; } syncKey();
  if (!concurrencyLoaded) { $("parallelism").value=String(snapshot.parallelism || 1); concurrencyLoaded=true; }
  updateSubmissionGroups();
  const group=submissionGroups.find(item => item.id===currentSubmissionId), scoped=tasks.filter(task => group?.task_ids.includes(task.id));
  if (!scoped.some(task => task.id===selectedId)) selectedId=(scoped.find(task => activeStages.has(task.stage) && task.stage!=="queued") || scoped.find(task => activeStages.has(task.stage)) || scoped[0])?.id || null;
  $("navCount").textContent = tasks.length; $("historyCount").textContent = tasks.length;
  updateProgress(); renderHistory(); renderSubmission();
  if (historyExpanded) updateProgress(historySelectedId,historyDetailRoot);
}
async function poll() {
  if (pollBusy) return; pollBusy = true;
  try { render(await api("/api/tasks")); $("connectionText").textContent = "本地服务已连接"; $("connectionText").parentElement.classList.remove("offline"); }
  catch { $("connectionText").textContent = "本地服务连接中断"; $("connectionText").parentElement.classList.add("offline"); }
  finally { pollBusy = false; }
  if (Date.now()-lastCachePoll > 10000) { lastCachePoll=Date.now(); refreshCache().catch(() => {}); }
}
async function refreshCache() {
  const {entries}=await api("/api/cache");
  cacheEntries=entries;
  renderCache();
}
function renderCache() {
  const query=$("cacheSearch").value.trim().toLocaleLowerCase();
  const rows=cacheEntries.filter(row => row.name.toLocaleLowerCase().includes(query));
  $("cacheCount").textContent=cacheEntries.length;
  $("navCacheCount").textContent=cacheEntries.length;
  $("cacheShown").textContent=`显示 ${rows.length} / ${cacheEntries.length} 个文件`;
  const empty=$("emptyCache");
  empty.hidden=rows.length>0;
  empty.querySelector("span").textContent=cacheEntries.length ? "没有找到匹配的视频" : "尚无可按内容匹配的上传记录";
  empty.querySelector("small").textContent=cacheEntries.length ? "请尝试其他视频名称，或清空搜索框。" : "新上传会自动保存记录；历史任务仍可继续原任务。";
  const table=$('cacheBody').closest('.table-scroll');
  table.hidden=rows.length===0;
  const markup=rows.map(row => `<tr><td title="${escapeHtml(row.name)}">${escapeHtml(row.name)}<small title="${escapeHtml(row.sha256)}">SHA-256 ${escapeHtml(row.sha256.slice(0,16))}…</small></td><td>${bytes(row.size)}</td><td><span class="badge ${row.status==="valid" ? "completed" : "paused"}">${({valid:"可复用",expired:"已过期",invalid:"已失效"})[row.status] || "不可用"}</span></td><td>${new Date(row.expires_at*1000).toLocaleString("zh-CN",{hour12:false})}</td><td>${Number(row.reuse_count)||0}</td></tr>`).join("");
  if ($("cacheBody").innerHTML !== markup) {
    const previousTop=table.scrollTop;
    $("cacheBody").innerHTML=markup;
    table.scrollTop=previousTop;
  }
}
async function taskAction(action, id=selectedId) {
  if (!id) return;
  try {
    if (action === "resume") await applyKey();
    await api(`/api/tasks/${id}/${action}`, {});
    if (action === "pause") toast("已暂停本地等待；已提交的云端任务会继续运行。");
    await poll();
  } catch(error) { toast(error.message, true); }
}
$("browseVideo").onclick = () => browse("video", $("browseVideo"));
$("openSettings").onclick = openSettings;
$("closeSettings").onclick = () => $("settingsDialog").close();
$("settingsDialog").addEventListener("close", () => {
  document.body.classList.remove("settings-open");
  $("apiKey").type="password";
  $("toggleKey").setAttribute("aria-label","显示 API Key");
});
$("browseOutput").onclick = () => browse("output", $("browseOutput"));
$("browseDirectory").onclick = () => browse("directory", $("browseDirectory"));
$("batchSameFolder").onchange = () => $("batchDirectoryRow").hidden=$('batchSameFolder').checked;
$("clearSelection").onclick = () => setSelection([]);
$("selectedVideos").onclick = event => { const b=event.target.closest("button[data-remove]"); if (b) setSelection(selectedPaths.filter((_,i) => i!==Number(b.dataset.remove))).catch(error => toast(error.message,true)); };
$("parallelism").onchange = async () => { try { await api("/api/concurrency", {parallelism:Number($("parallelism").value)}); toast("并发设置已更新；已开始的任务会继续处理。"); } catch(error) { toast(error.message,true); } };
$("refreshCache").onclick = () => refreshCache().catch(error => toast(error.message,true));
$("historySearch").oninput = renderHistory;
$("cacheSearch").oninput = () => { $("cacheBody").closest(".table-scroll").scrollTop=0; renderCache(); };
$("closeDetails").onclick=closeTaskDetails;
$("detailBackdrop").onclick=closeTaskDetails;
window.matchMedia("(max-width: 1100px)").addEventListener("change",event => { if (!event.matches && document.body.classList.contains("details-open")) closeTaskDetails(); });
document.addEventListener("keydown",event => {
  if ($("settingsDialog").open) return;
  if (!document.body.classList.contains("details-open")) return;
  if (event.key==="Escape") { event.preventDefault(); closeTaskDetails(); }
  if (event.key==="Tab") {
    const focusable=[...$("taskDetails").querySelectorAll('button:not([disabled]),a[href],input,select,[tabindex="0"]')].filter(element => element.getClientRects().length);
    const first=focusable[0],last=focusable[focusable.length-1];
    if (event.shiftKey && document.activeElement===first) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && document.activeElement===last) { event.preventDefault(); first.focus(); }
  }
});
$("submissionSelect").onchange = () => {
  currentSubmissionId=$("submissionSelect").value; submissionFilter="all";
  const group=submissionGroups.find(item => item.id===currentSubmissionId);
  const scoped=tasks.filter(task => group?.task_ids.includes(task.id));
  const task=scoped.find(item => item.stage==="failed") || scoped.find(item => activeStages.has(item.stage)) || scoped[0];
  if (task) selectTask(task.id); else renderSubmission();
};
$("submissionList").onclick = event => { const card=event.target.closest("button[data-task-id]"); if (card) selectTask(card.dataset.taskId,window.matchMedia("(max-width: 1100px)").matches); };
$("submissionSearch").oninput = () => { $("submissionList").scrollTop=0; renderSubmission(); };
document.querySelectorAll("[data-submission-filter]").forEach(button => button.onclick = () => { submissionFilter=button.dataset.submissionFilter; renderSubmission(); });
window.addEventListener("storage",event => { if (event.key===SUBMISSION_STORAGE) { savedSubmissions=loadSubmissions(); updateSubmissionGroups(); renderSubmission(); updateProgress(); } });
$("videoPath").addEventListener("input", () => { clearTimeout(probeTimer); selectedPaths=[$("videoPath").value.trim()].filter(Boolean); outputFollowsVideo = true; probeTimer = setTimeout(probe, 500); });
$("outputPath").addEventListener("input", () => outputFollowsVideo = false);
$("resetOutput").onclick = () => { if(selectedPaths.length>1) { $("batchSameFolder").checked=true; $("batchDirectoryRow").hidden=true; } else { outputFollowsVideo = true; probe(); } };
$("setKey").onclick = async () => { try { await applyKey(); toast(remembered ? "凭证已使用 Windows 加密保存，重启后可自动读取。" : "凭证仅在本次运行内存中使用。"); } catch(error) { toast(error.message,true); } };
$("forgetKey").onclick = async () => { try { await api("/api/key/forget", {}); $("apiKey").value=""; keyConfigured=false; remembered=false; $("rememberKey").checked=false; syncKey(); toast("已清除内存及本机保存的凭证，正在运行的任务不受影响。"); } catch(error) { toast(error.message,true); } };
$("toggleKey").onclick = () => { const shown = $("apiKey").type === "password"; $("apiKey").type = shown ? "text" : "password"; $("toggleKey").setAttribute("aria-label", shown ? "隐藏 API Key" : "显示 API Key"); };
$("rememberKey").onchange = syncKey;
$("taskForm").onsubmit = async event => {
  event.preventDefault(); $("formError").hidden=true; $("batchResult").hidden=true; $("startTask").disabled=true;
  try {
    if (!selectedPaths.length && !$("videoPath").value.trim()) throw new Error("请先选择视频。");
    if (!keyConfigured && !$("apiKey").value.trim()) { openSettings(); $("apiKey").focus(); throw new Error("请先在接入设置中填写 MediaKit API Key。"); }
    await applyKey();
    const batchId=crypto.randomUUID().replaceAll("-", ""), submittedAt=Date.now()/1000;
    const shared = {language:$("language").value, speaker_info:$("speakerInfo").checked, force_upload:$("forceUpload").checked,extract_audio:$("extractAudio").checked,batch_id:batchId};
    if (selectedPaths.length > 1) {
      const output_dir=$("batchSameFolder").checked ? "" : $("batchOutputDir").value.trim();
      if (!$("batchSameFolder").checked && !output_dir) throw new Error("请选择批量字幕保存的文件夹。");
      const result=await api("/api/tasks/batch", {...shared, videos:selectedPaths, output_dir, parallelism:Number($("parallelism").value)});
      rememberSubmission(result.batch_id || batchId,result.batch_submitted_at || submittedAt,result.tasks,result.skipped);
      if(result.tasks.length) selectedId=result.tasks[0].id;
      $("batchResult").textContent=`已加入 ${result.tasks.length} 个任务，跳过 ${result.skipped.length} 个视频。` + (result.skipped.length ? " 跳过原因见“本次提交”下方。" : "");
      $("batchResult").hidden=false; await poll(); toast(result.tasks.length ? "批量任务已加入队列。" : "没有新增任务，请查看跳过原因。", !result.tasks.length);
    } else {
      await api("/api/concurrency", {parallelism:Number($("parallelism").value)});
      const result = await api("/api/tasks", {...shared, video:$("videoPath").value.trim(), output:$("outputPath").value.trim()});
      rememberSubmission(result.task.batch_id || batchId,result.task.batch_submitted_at || submittedAt,[result.task]);
      selectedId = result.task.id; await poll(); toast("任务已加入队列。");
    }
  } catch(error) { $("formError").textContent=error.message; $("formError").hidden=false; }
  finally { $("startTask").disabled=false; }
};
$("pauseTask").onclick = () => taskAction("pause");
$("resumeTask").onclick = () => taskAction("resume");
$("openOutput").onclick = () => taskAction("open-folder");
$("shutdownApp").onclick = async () => { if (!window.confirm("退出后将停止本地处理并清除内存中的 API Key。勾选记住的加密凭证会保留；已提交的云端任务会继续运行。确定退出吗？")) return; try { await api("/api/shutdown", {}); toast("本地服务已退出，可双击启动入口重新打开。"); } catch(error) { toast(error.message,true); } };
$("historyBody").onclick = event => { const button=event.target.closest("button[data-action]"); if (!button) return; if (button.dataset.action === "view") openHistoryDetails(button.dataset.id); else taskAction(button.dataset.action, button.dataset.id); };
document.querySelectorAll("[data-filter]").forEach(button => button.onclick = () => { filter=button.dataset.filter; document.querySelectorAll("[data-filter]").forEach(b => b.classList.toggle("selected", b===button)); renderHistory(); });
function syncNavigation() {
  const target=location.hash || "#workspace";
  document.querySelectorAll(".sidebar .nav-item").forEach(link => {
    const selected=link.getAttribute("href")===target;
    link.classList.toggle("active",selected);
    if (selected) link.setAttribute("aria-current","location"); else link.removeAttribute("aria-current");
  });
}
window.addEventListener("hashchange",syncNavigation);
syncNavigation();
initializeHistoryDetails();
function initializePanelAlignment() {
  const panels=[$("history"),$("uploadCache")];
  const reducedMotion=window.matchMedia("(prefers-reduced-motion: reduce)");
  const storageKey="videotrans.panelAlignment.v1";
  function readPreferences() {
    try {
      const saved=JSON.parse(localStorage.getItem(storageKey));
      const duration=Number(saved?.durationMs);
      return {enabled:typeof saved?.enabled==="boolean" ? saved.enabled : true,
        durationMs:Number.isFinite(duration) && duration>=300 && duration<=2000 ? Math.round(duration/100)*100 : 800};
    } catch { return {enabled:true,durationMs:800}; }
  }
  let preferences=readPreferences();
  let idleTimer, animationFrame, lastWheelAt=-Infinity, animating=false, released=null, alignedPanel=null;
  const inset=panel => parseFloat(getComputedStyle(panel).scrollMarginTop) || 0;
  const distance=panel => panel.getBoundingClientRect().top-inset(panel);
  const threshold=() => Math.min(180,Math.max(70,innerHeight*.2));
  const blocked=() => !preferences.enabled || $("settingsDialog").open || document.body.classList.contains("details-open");
  function renderPreferences() {
    $("alignmentEnabled").checked=preferences.enabled;
    $("alignmentDuration").value=String(preferences.durationMs);
    $("alignmentDuration").disabled=!preferences.enabled;
    const label=(preferences.durationMs/1000).toFixed(1)+" 秒完成";
    $("alignmentDurationLabel").textContent=label;
    $("alignmentDuration").setAttribute("aria-valuetext",label);
    $("alignmentSpeedControls").classList.toggle("disabled",!preferences.enabled);
  }
  function applyPreferences() {
    cancelAlignment(); released=null; alignedPanel=null;
    renderPreferences();
    try { localStorage.setItem(storageKey,JSON.stringify(preferences)); }
    catch { toast("设置已生效，但浏览器未能记住；刷新后可能恢复默认。",true); }
  }
  $("alignmentEnabled").onchange=() => { preferences.enabled=$("alignmentEnabled").checked; applyPreferences(); };
  $("alignmentDuration").oninput=() => { preferences.durationMs=Number($("alignmentDuration").value); applyPreferences(); };
  window.addEventListener("storage",event => {
    if (event.key!==storageKey) return;
    preferences=readPreferences(); cancelAlignment(); released=null; alignedPanel=null; renderPreferences();
  });
  renderPreferences();
  function canConsumeWheel(target,panel,delta) {
    if (!(target instanceof Element) || !panel.contains(target)) return false;
    for (let element=target; element && panel.contains(element); element=element.parentElement) {
      if (!/^(auto|scroll)$/.test(getComputedStyle(element).overflowY)) continue;
      const max=element.scrollHeight-element.clientHeight;
      if (max>1 && (delta<0 ? element.scrollTop>1 : element.scrollTop<max-1)) return true;
    }
    return false;
  }
  function cancelAlignment() {
    clearTimeout(idleTimer);
    cancelAnimationFrame(animationFrame);
    lastWheelAt=-Infinity;
    animating=false;
  }
  function animateAlignment(top) {
    if (reducedMotion.matches) { window.scrollTo({top,behavior:"instant"}); return; }
    const from=scrollY, delta=top-from, started=performance.now();
    const duration=preferences.durationMs;
    animating=true;
    function step(now) {
      const progress=Math.min(1,(now-started)/duration);
      const eased=(1-Math.cos(Math.PI*progress))/2;
      window.scrollTo({top:from+delta*eased,behavior:"instant"});
      if (progress<1) animationFrame=requestAnimationFrame(step);
      else animating=false;
    }
    animationFrame=requestAnimationFrame(step);
  }
  function alignNearbyPanel() {
    if (animating || blocked() || performance.now()-lastWheelAt>900) return;
    if (released && Math.abs(distance(released.panel))>threshold()) released=null;
    const candidates=panels.filter(panel => panel!==released?.panel
      && panel.getBoundingClientRect().height<=innerHeight-inset(panel)+1
      && Math.abs(distance(panel))<=threshold());
    candidates.sort((a,b) => Math.abs(distance(a))-Math.abs(distance(b)));
    const panel=candidates[0];
    if (!panel || Math.abs(distance(panel))<=2) return;
    const max=document.scrollingElement.scrollHeight-innerHeight;
    const top=Math.max(0,Math.min(max,scrollY+distance(panel)));
    if (Math.abs(top-scrollY)<=2) return;
    alignedPanel=panel;
    animateAlignment(top);
  }
  function scheduleAlignment() {
    clearTimeout(idleTimer);
    idleTimer=setTimeout(alignNearbyPanel,240);
  }
  document.addEventListener("wheel",event => {
    if (!event.deltaY || event.ctrlKey || Math.abs(event.deltaX)>Math.abs(event.deltaY) || blocked()) return;
    // New input interrupts an automatic adjustment; native wheel scrolling always wins.
    if (animating) cancelAlignment();
    lastWheelAt=performance.now();
    const direction=Math.sign(event.deltaY);
    if (released && released.direction!==direction) released=null;
    for (const panel of panels) {
      const wasAligned=panel===alignedPanel && Math.abs(distance(panel))<=threshold();
      if ((wasAligned || Math.abs(distance(panel))<=2) && !canConsumeWheel(event.target,panel,event.deltaY)) {
        // Do not pull a panel back when its table hands scrolling to the page.
        released={panel,direction};
        break;
      }
    }
    scheduleAlignment();
  },{passive:true});
  window.addEventListener("scroll",() => {
    if (alignedPanel && Math.abs(distance(alignedPanel))>threshold()) alignedPanel=null;
    const aligned=panels.find(panel => Math.abs(distance(panel))<=2);
    if (aligned) alignedPanel=aligned;
    if (!animating && performance.now()-lastWheelAt<900) scheduleAlignment();
  },{passive:true});
  document.addEventListener("pointerdown",cancelAlignment,{passive:true});
  document.addEventListener("keydown",cancelAlignment,{capture:true});
  window.addEventListener("resize",() => { cancelAlignment(); released=null; alignedPanel=null; });
}
initializePanelAlignment();
(async () => {
  try { const initial=await api("/api/bootstrap"); token=initial.token; await setSelection([]); render(initial); await poll(); setInterval(poll, 1200); }
  catch(error) { toast(error.message,true); $("connectionText").textContent="本地服务连接中断"; }
})();
