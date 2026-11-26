/* 访谈字幕说话人标注 —— 前端逻辑。
 * 每次人工操作（确认/改签/撤销）后，服务端返回人工标注与重算建议的最新状态，
 * 前端整体重渲染；操作失败（冲突/求解失败）时只提示错误，界面保持原状。
 */
"use strict";

let state = null; // 服务端返回的完整状态

const $ = (id) => document.getElementById(id);
const PERSON_COLORS = 6;

function personIndex(name) {
  if (!state) return 0;
  const i = state.people.findIndex((p) => p.name === name);
  return i >= 0 ? i % PERSON_COLORS : 0;
}

function chip(name) {
  const span = document.createElement("span");
  span.className = `chip chip-${personIndex(name)}`;
  span.textContent = name;
  return span;
}

function fmtTime(t) {
  const m = Math.floor(t / 60);
  const s = t - m * 60;
  return `${m}:${s.toFixed(1).padStart(4, "0")}`;
}

function showError(msg) {
  const b = $("banner");
  b.textContent = msg;
  b.classList.remove("hidden");
}
function clearError() {
  $("banner").classList.add("hidden");
}

async function api(path, options = {}) {
  const resp = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.error || `请求失败（${resp.status}）`);
  }
  return data;
}

async function uploadPayload(payload) {
  clearError();
  try {
    state = await api("/api/sessions", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    render();
  } catch (e) {
    showError(e.message);
  }
}

async function setLabel(segId, name) {
  if (!state || !name) return;
  clearError();
  try {
    state = await api(`/api/sessions/${state.session_id}/labels`, {
      method: "POST",
      body: JSON.stringify({ segment_id: segId, name }),
    });
    render();
  } catch (e) {
    showError(e.message); // 冲突或求解失败：服务端已保留原状态，界面不变
  }
}

async function unsetLabel(segId) {
  if (!state) return;
  clearError();
  try {
    state = await api(
      `/api/sessions/${state.session_id}/labels/${encodeURIComponent(segId)}`,
      { method: "DELETE" }
    );
    render();
  } catch (e) {
    showError(e.message);
  }
}

function render() {
  if (!state) return;
  $("emptyHint").classList.add("hidden");
  $("segTable").classList.remove("hidden");
  $("meta").classList.remove("hidden");

  $("sessionInfo").textContent = `会话 ${state.session_id}`;
  $("exportBtn").disabled = false;

  const chips = $("peopleChips");
  chips.innerHTML = "";
  for (const p of state.people) {
    const c = chip(p.name);
    const cnt = document.createElement("span");
    cnt.className = "score";
    cnt.textContent = `已确认 ${p.confirmed} 段`;
    chips.appendChild(c);
    chips.appendChild(cnt);
  }

  const nConfirmed = state.segments.filter((s) => s.confirmed).length;
  const nSuggested = state.segments.filter((s) => s.suggestion).length;
  $("stats").textContent =
    `共 ${state.segments.length} 段｜已确认 ${nConfirmed}｜建议 ${nSuggested}｜` +
    `未标注 ${state.segments.length - nConfirmed - nSuggested}｜` +
    `建议总分 ${state.total_score}`;

  const body = $("segBody");
  body.innerHTML = "";
  state.segments.forEach((seg, idx) => {
    const tr = document.createElement("tr");
    if (seg.confirmed) tr.className = "row-confirmed";

    const tdIdx = document.createElement("td");
    tdIdx.textContent = idx + 1;
    tr.appendChild(tdIdx);

    const tdTime = document.createElement("td");
    tdTime.className = "time";
    tdTime.textContent = `${fmtTime(seg.start)} – ${fmtTime(seg.end)}`;
    tr.appendChild(tdTime);

    const tdText = document.createElement("td");
    tdText.className = "text";
    tdText.textContent = seg.text || "";
    tr.appendChild(tdText);

    // 已确认
    const tdConf = document.createElement("td");
    if (seg.confirmed) {
      tdConf.appendChild(chip(seg.confirmed));
      const undo = document.createElement("button");
      undo.className = "mini danger";
      undo.textContent = "撤销";
      undo.title = "撤销该段的已确认标注";
      undo.onclick = () => unsetLabel(seg.id);
      tdConf.appendChild(undo);
    } else {
      tdConf.innerHTML = '<span class="muted">—</span>';
    }
    tr.appendChild(tdConf);

    // 自动建议
    const tdSug = document.createElement("td");
    if (seg.suggestion) {
      tdSug.appendChild(chip(seg.suggestion.name));
      const sc = document.createElement("span");
      sc.className = "score";
      sc.textContent = `得分 ${seg.suggestion.score.toFixed(3)}`;
      tdSug.appendChild(sc);
      if (!seg.confirmed) {
        const ok = document.createElement("button");
        ok.className = "mini";
        ok.textContent = "确认";
        ok.title = "采纳该建议为已确认标注";
        ok.onclick = () => setLabel(seg.id, seg.suggestion.name);
        tdSug.appendChild(ok);
      }
    } else {
      tdSug.innerHTML = '<span class="muted">留空</span>';
    }
    tr.appendChild(tdSug);

    // 标注 / 改签
    const tdEdit = document.createElement("td");
    tdEdit.className = "edit-cell";
    const sel = document.createElement("select");
    const opt0 = document.createElement("option");
    opt0.value = "";
    opt0.textContent = "选择姓名…";
    sel.appendChild(opt0);
    for (const p of state.people) {
      const o = document.createElement("option");
      o.value = p.name;
      o.textContent = p.name;
      sel.appendChild(o);
    }
    const inp = document.createElement("input");
    inp.type = "text";
    inp.placeholder = "或新姓名";
    inp.maxLength = 32;
    const apply = document.createElement("button");
    apply.className = "mini";
    apply.textContent = seg.confirmed ? "改签" : "标注";
    apply.onclick = () => {
      const name = (inp.value || sel.value).trim();
      if (!name) {
        showError("请先选择或输入姓名");
        return;
      }
      setLabel(seg.id, name);
    };
    tdEdit.appendChild(sel);
    tdEdit.appendChild(inp);
    tdEdit.appendChild(apply);
    tr.appendChild(tdEdit);

    body.appendChild(tr);
  });
}

$("fileInput").addEventListener("change", (ev) => {
  const file = ev.target.files[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = () => {
    try {
      uploadPayload(JSON.parse(reader.result));
    } catch (e) {
      showError(`JSON 解析失败：${e.message}`);
    }
  };
  reader.readAsText(file);
  ev.target.value = "";
});

$("loadSample").addEventListener("click", async () => {
  clearError();
  try {
    const resp = await fetch("/sample.json");
    if (!resp.ok) throw new Error("样例加载失败");
    uploadPayload(await resp.json());
  } catch (e) {
    showError(e.message);
  }
});

$("exportBtn").addEventListener("click", () => {
  if (!state) return;
  window.location = `/api/sessions/${state.session_id}/export`;
});
