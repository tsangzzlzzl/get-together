#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
一路同行 - 本地旅行规划 Web 服务（纯标准库）

启动：
  python3 scripts/travel_web.py --host 127.0.0.1 --port 8000
然后浏览器打开 http://127.0.0.1:8000/ ，输入 出发地/目的地/天数/总预算/人数 生成行程，
在页面上可手动增删/调整每日项（改单价、数量、分类、上移/下移）并实时重算预算。

HTTP API：
  GET  /                     本地单页（内嵌 HTML/CSS/JS，无外部依赖）
  GET  /api/itinerary        当前行程（未生成 404）
  GET  /api/health           {"ok":true}
  POST /api/generate         {origin,destination,days,budget,people,start_date?} 或 {text}
  POST /api/itinerary/edit   {ops:[{op:add|update|delete|move,...}]} → 重算后的完整行程

安全：默认仅绑定 127.0.0.1，无登录；请求体上限 1MB；外部数据源密钥只经环境变量由
travel_providers 读取；所有错误返回 JSON（不返回堆栈）。
"""

import argparse
import copy
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

try:
    from travel_planner import (apply_ops, generate_itinerary, parse_request)
    from travel_providers import ProviderClient
except ImportError:  # 作为包被导入时
    from scripts.travel_planner import (apply_ops, generate_itinerary, parse_request)
    from scripts.travel_providers import ProviderClient

MAX_BODY_BYTES = 1024 * 1024
HTML_PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>一路同行 · 旅行规划</title>
<style>
  :root { --bg:#f4f6fa; --card:#fff; --text:#1f2937; --muted:#6b7280; --brand:#2563eb;
          --line:#e5e7eb; --ok:#059669; --warn:#d97706; --danger:#dc2626; --ref:#7c3aed; }
  * { box-sizing: border-box; }
  body { margin:0; background:var(--bg); color:var(--text);
         font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif; }
  header { padding:20px 24px 8px; }
  h1 { margin:0 0 4px; font-size:22px; }
  header p { margin:0; color:var(--muted); font-size:13px; }
  .wrap { max-width:1120px; margin:0 auto; padding:0 16px 48px; }
  .panel { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:16px; margin-top:16px; }
  .trip-form { display:flex; flex-wrap:wrap; gap:12px; align-items:flex-end; }
  .trip-form label { display:flex; flex-direction:column; font-size:12px; color:var(--muted); gap:4px; }
  input, select { border:1px solid var(--line); border-radius:6px; padding:6px 8px; font-size:14px; color:var(--text); background:#fff; }
  input[type=number] { width:90px; }
  button { border:1px solid var(--line); border-radius:6px; background:#fff; padding:6px 12px; cursor:pointer; font-size:13px; }
  button:hover { background:#f9fafb; }
  button.primary { background:var(--brand); color:#fff; border-color:var(--brand); }
  button.primary:hover { background:#1d4ed8; }
  button.danger { color:var(--danger); }
  .status { font-size:13px; color:var(--muted); }
  .status.error { color:var(--danger); }
  .trip-title { font-size:16px; font-weight:600; margin-bottom:8px; }
  .budget-grid { display:flex; flex-wrap:wrap; gap:10px; margin-top:10px; }
  .budget-cell { flex:1 1 150px; border:1px solid var(--line); border-radius:10px; padding:10px 12px; background:#fafbff; }
  .budget-cell .k { font-size:12px; color:var(--muted); }
  .budget-cell .v { font-size:18px; font-weight:600; margin-top:2px; }
  .budget-cell.over .v { color:var(--danger); }
  .budget-cell.within .v { color:var(--ok); }
  .tip { margin-top:10px; padding:10px 12px; border-radius:8px; background:#fff7ed; border:1px solid #fed7aa; color:#9a3412; font-size:13px; }
  .tip.ok { background:#ecfdf5; border-color:#a7f3d0; color:#065f46; }
  .warn-list { margin:8px 0 0; padding-left:18px; font-size:12px; color:var(--muted); }
  .cat-table { width:100%; border-collapse:collapse; margin-top:12px; font-size:14px; }
  .cat-table td { padding:6px 4px; border-top:1px dashed var(--line); }
  .cat-table td:last-child { text-align:right; font-variant-numeric: tabular-nums; }
  .day-card { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:14px 16px; margin-top:16px; }
  .day-head { display:flex; justify-content:space-between; align-items:baseline; margin-bottom:8px; }
  .day-title { font-size:16px; font-weight:600; }
  .day-date { color:var(--muted); font-size:12px; margin-left:8px; }
  .day-subtotal { font-size:13px; color:var(--muted); }
  .item-row { border-top:1px solid var(--line); padding:10px 0; }
  .item-main { display:flex; flex-wrap:wrap; gap:6px; align-items:center; }
  .item-main .f-name { flex:1 1 220px; min-width:180px; }
  .item-main .f-unit { width:64px; }
  .item-main .f-price { width:82px; }
  .item-main .f-qty { width:64px; }
  .times { color:var(--muted); }
  .amount { min-width:88px; text-align:right; font-weight:600; font-variant-numeric: tabular-nums; }
  .badge { display:inline-block; padding:2px 8px; border-radius:999px; font-size:11px; border:1px solid transparent; white-space:nowrap; }
  .badge.live { background:#dcfce7; color:#166534; border-color:#86efac; }
  .badge.reference { background:#ede9fe; color:#5b21b6; border-color:#c4b5fd; }
  .badge.manual { background:#fef3c7; color:#92400e; border-color:#fcd34d; }
  .ops { margin-left:auto; display:flex; gap:4px; }
  .meta { margin-top:4px; font-size:11px; color:var(--muted); line-height:1.5; word-break:break-all; }
  .add-form { margin-top:10px; padding-top:10px; border-top:1px dashed var(--line); display:flex; flex-wrap:wrap; gap:6px; align-items:center; }
  .add-form .a-name { flex:1 1 180px; }
  .add-form .a-price { width:84px; }
  .add-form .a-qty { width:64px; }
  .add-form .a-unit { width:64px; }
  @media (max-width: 720px) {
    .item-main .f-name { flex-basis:100%; }
    .ops { margin-left:0; }
  }
</style>
</head>
<body>
<header>
  <h1>一路同行 · 旅行规划</h1>
  <p>输入出发地 / 目的地 / 天数 / 总预算 / 人数，生成逐日行程与费用汇总；可手动增删、调整每日项并实时重算。</p>
</header>
<div class="wrap">
  <section class="panel">
    <div class="trip-form">
      <label>出发地<input id="origin" value="广州"></label>
      <label>目的地<input id="destination" value="杭州"></label>
      <label>天数<input id="days" type="number" min="1" value="5"></label>
      <label>总预算（元）<input id="budget" type="number" min="0" step="1" value="5000"></label>
      <label>人数<input id="people" type="number" min="1" value="3"></label>
      <label>出发日期（可选）<input id="start-date" type="date"></label>
      <button id="btn-generate" class="primary" type="button">生成行程</button>
      <span id="gen-status" class="status"></span>
    </div>
    <div class="status" style="margin-top:8px">价格标注说明：
      <span class="badge live">实时价</span> 来自外部接口查询结果；
      <span class="badge reference">参考价</span> 为本地参考价（非实时，接口不可用时自动降级）；
      <span class="badge manual">手动编辑</span> 为你在页面手动修改/新增的价格。每项均展示来源与获取时间。
    </div>
  </section>

  <section id="summary" class="panel" style="display:none"></section>
  <main id="days"></main>
</div>

<script>
const CATEGORY_LABELS = {transport: "交通", lodging: "住宿", tickets: "门票", food: "餐饮", other: "其他"};
const PRICE_LABELS = {live: "实时价", reference: "参考价", manual: "手动编辑"};
let state = null;

function esc(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}
function money(n) { return (Number(n) || 0).toFixed(2); }
function num(n) { return Number.isFinite(Number(n)) ? String(Number(n)) : "0"; }
function setStatus(msg, isError) {
  const el = document.getElementById("gen-status");
  el.textContent = msg || "";
  el.className = "status" + (isError ? " error" : "");
}

async function api(path, opts) {
  opts = opts || {};
  const init = {method: opts.method || "GET", headers: {}};
  if (opts.body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(opts.body);
  }
  const resp = await fetch(path, init);
  let data = null;
  try { data = await resp.json(); } catch (e) { data = {ok: false, error: "响应解析失败"}; }
  if (!resp.ok || data.ok === false) {
    throw new Error((data && data.error) || ("请求失败 HTTP " + resp.status));
  }
  return data;
}

async function generate() {
  const payload = {
    origin: document.getElementById("origin").value.trim(),
    destination: document.getElementById("destination").value.trim(),
    days: Number(document.getElementById("days").value),
    budget: Number(document.getElementById("budget").value),
    people: Number(document.getElementById("people").value)
  };
  const sd = document.getElementById("start-date").value;
  if (sd) payload.start_date = sd;
  setStatus("正在生成行程…", false);
  try {
    const data = await api("/api/generate", {method: "POST", body: payload});
    state = data.itinerary;
    document.getElementById("summary").style.display = "";
    renderAll();
    setStatus("已生成，可手动编辑并实时重算。", false);
  } catch (err) {
    setStatus(err.message, true);
  }
}

async function editOps(ops) {
  try {
    const data = await api("/api/itinerary/edit", {method: "POST", body: {ops: ops}});
    state = data.itinerary;
    return state;
  } catch (err) {
    setStatus("编辑未生效：" + err.message, true);
    renderAll();
    throw err;
  }
}

function renderSummary() {
  const el = document.getElementById("summary");
  if (!state) { el.style.display = "none"; return; }
  el.style.display = "";
  const s = state.summary, trip = state.trip;
  const s2 = state.days[0] && state.days[state.days.length - 1];
  let catsHtml = "";
  Object.keys(CATEGORY_LABELS).forEach(function(key) {
    const cat = (s.by_category && s.by_category[key]) || {label: CATEGORY_LABELS[key], amount: 0};
    catsHtml += "<tr><td>" + esc(cat.label) + "</td><td id=\"cat-" + key + "\">¥" + money(cat.amount) + "</td></tr>";
  });
  const overClass = s.over_budget ? "over" : "within";
  const pb = s.price_breakdown || {};
  let html = "";
  html += "<div class=\"trip-title\">" + esc(trip.origin) + " → " + esc(trip.destination) + "｜" + trip.days + " 天 " + (trip.nights || 0) + " 晚｜" + trip.people + " 人｜出发 " + esc(trip.start_date) + "</div>";
  html += "<div class=\"budget-grid\">";
  html += "<div class=\"budget-cell\"><div class=\"k\">总花费</div><div class=\"v\" id=\"sum-total\">¥" + money(s.total) + "</div></div>";
  html += "<div class=\"budget-cell\"><div class=\"k\">总预算</div><div class=\"v\" id=\"sum-budget\">¥" + money(s.budget) + "</div></div>";
  html += "<div class=\"budget-cell " + overClass + "\"><div class=\"k\">" + (s.over_budget ? "超支" : "预算内剩余") + "</div><div class=\"v\" id=\"sum-remaining\">" + (s.over_budget ? "超 ¥" + money(s.over_amount) : "¥" + money(s.remaining)) + "</div></div>";
  html += "<div class=\"budget-cell\"><div class=\"k\">人均花费</div><div class=\"v\" id=\"sum-per-person\">¥" + money(s.per_person) + "</div></div>";
  html += "</div>";
  html += "<table class=\"cat-table\">" + catsHtml + "</table>";
  html += "<div class=\"tip " + (s.over_budget ? "" : "ok") + "\" id=\"sum-tip\">" + (s.over_budget ? esc(s.over_budget_tip) : "当前行程在预算内。") + "</div>";
  html += "<div class=\"status\" style=\"margin-top:8px\">价格标注：实时价 <b id=\"sum-live\">" + (pb.live || 0) + "</b> 项 / 参考价 <b id=\"sum-ref\">" + (pb.reference || 0) + "</b> 项 / 手动编辑 <b id=\"sum-manual\">" + (pb.manual || 0) + "</b> 项</div>";
  if (state.warnings && state.warnings.length) {
    html += "<ul class=\"warn-list\">";
    state.warnings.forEach(function(w) { html += "<li>" + esc(w) + "</li>"; });
    html += "</ul>";
  }
  el.innerHTML = html;
}

function categoryOptions(selected) {
  return Object.keys(CATEGORY_LABELS).map(function(key) {
    return "<option value=\"" + key + "\"" + (selected === key ? " selected" : "") + ">" + CATEGORY_LABELS[key] + "</option>";
  }).join("");
}

function rowHtml(day, item) {
  const label = PRICE_LABELS[item.price_type] || item.price_type || "参考价";
  let meta = "来源：" + esc(item.source) + " ｜ 获取时间：" + esc(item.fetched_at);
  if (item.hours) meta += " ｜ 开放信息：" + esc(item.hours);
  return "<div class=\"item-row\" data-day=\"" + day.day + "\" data-id=\"" + esc(item.id) + "\">" +
    "<div class=\"item-main\">" +
      "<input class=\"f-name\" data-field=\"name\" value=\"" + esc(item.name) + "\" title=\"名称\">" +
      "<select class=\"f-cat\" data-field=\"category\" title=\"分类\">" + categoryOptions(item.category) + "</select>" +
      "<input class=\"f-unit\" data-field=\"unit\" value=\"" + esc(item.unit || "项") + "\" title=\"单位\">" +
      "<span class=\"times\">¥</span><input type=\"number\" class=\"f-price\" data-field=\"unit_price\" min=\"0\" step=\"0.01\" value=\"" + num(item.unit_price) + "\" title=\"单价\">" +
      "<span class=\"times\">×</span><input type=\"number\" class=\"f-qty\" data-field=\"quantity\" min=\"0.01\" step=\"1\" value=\"" + num(item.quantity) + "\" title=\"数量\">" +
      "<span class=\"amount\" data-role=\"amount\">¥" + money(item.amount) + "</span>" +
      "<span class=\"badge " + esc(item.price_type) + "\">" + esc(label) + "</span>" +
      "<span class=\"ops\">" +
        "<button type=\"button\" data-act=\"up\" title=\"上移\">↑</button>" +
        "<button type=\"button\" data-act=\"down\" title=\"下移\">↓</button>" +
        "<button type=\"button\" class=\"danger\" data-act=\"del\">删除</button>" +
      "</span>" +
    "</div>" +
    "<div class=\"meta\">" + meta + (item.note ? " ｜ " + esc(item.note) : "") + "</div>" +
  "</div>";
}

function renderDays() {
  const el = document.getElementById("days");
  if (!state) { el.innerHTML = ""; return; }
  let html = "";
  state.days.forEach(function(day) {
    let subtotal = 0;
    day.items.forEach(function(it) { subtotal += Number(it.amount) || 0; });
    html += "<section class=\"day-card\" data-day=\"" + day.day + "\">";
    html += "<div class=\"day-head\"><div><span class=\"day-title\">" + esc(day.title) + "</span><span class=\"day-date\">" + esc(day.date) + "</span></div>";
    html += "<div class=\"day-subtotal\" data-role=\"day-subtotal\">当日小计 ¥" + money(subtotal) + "</div></div>";
    html += "<div class=\"items\">";
    day.items.forEach(function(item) { html += rowHtml(day, item); });
    html += "</div>";
    html += "<form class=\"add-form\" data-day=\"" + day.day + "\">";
    html += "<input class=\"a-name\" placeholder=\"新增项目名称（如：晚餐、加住一晚、伴手礼）\" required>";
    html += "<select class=\"a-cat\">" + categoryOptions("food") + "</select>";
    html += "<input class=\"a-unit\" placeholder=\"单位\" value=\"项\">";
    html += "<span class=\"times\">¥</span><input type=\"number\" class=\"a-price\" placeholder=\"单价\" min=\"0\" step=\"0.01\" value=\"0\" required>";
    html += "<span class=\"times\">×</span><input type=\"number\" class=\"a-qty\" placeholder=\"数量\" min=\"0.01\" step=\"1\" value=\"1\" required>";
    html += "<button type=\"submit\">添加</button>";
    html += "</form>";
    html += "</section>";
  });
  el.innerHTML = html;
}

function renderAll() { renderSummary(); renderDays(); }

function findItem(itemId) {
  if (!state) return null;
  for (let i = 0; i < state.days.length; i++) {
    for (let j = 0; j < state.days[i].items.length; j++) {
      if (state.days[i].items[j].id === itemId) return state.days[i].items[j];
    }
  }
  return null;
}

function updateRowMeta(row, item) {
  if (!row || !item) return;
  row.querySelector(".amount").textContent = "¥" + money(item.amount);
  const badge = row.querySelector(".badge");
  if (badge) {
    badge.className = "badge " + item.price_type;
    badge.textContent = PRICE_LABELS[item.price_type] || item.price_type || "参考价";
  }
  const metaEl = row.querySelector(".meta");
  if (metaEl) {
    let meta = "来源：" + item.source + " ｜ 获取时间：" + item.fetched_at;
    if (item.hours) meta += " ｜ 开放信息：" + item.hours;
    if (item.note) meta += " ｜ " + item.note;
    metaEl.textContent = meta;
  }
}

function recalcLocal() {
  if (!state) return;
  const totals = {transport: 0, lodging: 0, tickets: 0, food: 0, other: 0};
  let grand = 0;
  document.querySelectorAll(".item-row").forEach(function(row) {
    const price = parseFloat(row.querySelector(".f-price").value) || 0;
    const qty = parseFloat(row.querySelector(".f-qty").value) || 0;
    const amount = Math.round(price * qty * 100) / 100;
    row.querySelector(".amount").textContent = "¥" + money(amount);
    const cat = row.querySelector(".f-cat").value;
    if (totals[cat] === undefined) totals[cat] = 0;
    totals[cat] += amount;
    grand += amount;
  });
  grand = Math.round(grand * 100) / 100;
  Object.keys(totals).forEach(function(cat) {
    const el = document.getElementById("cat-" + cat);
    if (el) el.textContent = "¥" + money(totals[cat]);
  });
  document.querySelectorAll(".day-card").forEach(function(card) {
    let sub = 0;
    card.querySelectorAll(".item-row").forEach(function(row) {
      const p = parseFloat(row.querySelector(".f-price").value) || 0;
      const q = parseFloat(row.querySelector(".f-qty").value) || 0;
      sub += Math.round(p * q * 100) / 100;
    });
    const subEl = card.querySelector("[data-role='day-subtotal']");
    if (subEl) subEl.textContent = "当日小计 ¥" + money(sub);
  });
  const budget = Number(state.trip.budget) || 0;
  const people = Number(state.trip.people) || 1;
  const over = grand > budget + 1e-9;
  const overAmount = over ? Math.round((grand - budget) * 100) / 100 : 0;
  const remaining = Math.round((budget - grand) * 100) / 100;
  const totalEl = document.getElementById("sum-total");
  if (totalEl) totalEl.textContent = "¥" + money(grand);
  const remEl = document.getElementById("sum-remaining");
  if (remEl) remEl.textContent = over ? ("超 ¥" + money(overAmount)) : ("¥" + money(remaining));
  const perEl = document.getElementById("sum-per-person");
  if (perEl) perEl.textContent = "¥" + money(grand / people);
  const tipEl = document.getElementById("sum-tip");
  if (tipEl) {
    if (over) {
      tipEl.className = "tip";
      tipEl.textContent = "超支 " + money(overAmount) + " 元（预算 " + money(budget) + " 元，预计总花费 " + money(grand) + " 元）；可考虑选择更经济的交通（如普速列车）、经济型酒店或减少付费景点。";
    } else {
      tipEl.className = "tip ok";
      tipEl.textContent = "当前行程在预算内。";
    }
  }
  const remCell = remEl ? remEl.closest(".budget-cell") : null;
  if (remCell) remCell.className = "budget-cell " + (over ? "over" : "within");
}

function rowFields(row) {
  return {
    name: row.querySelector(".f-name").value,
    category: row.querySelector(".f-cat").value,
    unit: row.querySelector(".f-unit").value,
    unit_price: Number(row.querySelector(".f-price").value),
    quantity: Number(row.querySelector(".f-qty").value)
  };
}

function saveRow(row) {
  return editOps([{op: "update", item_id: row.dataset.id, fields: rowFields(row)}]).then(function(it) {
    updateRowMeta(row, findItem(row.dataset.id));
    renderSummary();
    return it;
  }).catch(function() {});
}

function queueRowSave(row) {
  if (row._saveTimer) clearTimeout(row._saveTimer);
  row._saveTimer = setTimeout(function() { row._saveTimer = null; saveRow(row); }, 600);
}

document.getElementById("btn-generate").addEventListener("click", function() { generate(); });

document.getElementById("days").addEventListener("input", function(e) {
  if (e.target.matches(".f-price, .f-qty")) {
    recalcLocal();
    const row = e.target.closest(".item-row");
    if (row) queueRowSave(row);
  }
});

document.getElementById("days").addEventListener("change", function(e) {
  if (e.target.matches(".f-name, .f-cat, .f-unit, .f-price, .f-qty")) {
    const row = e.target.closest(".item-row");
    if (row) {
      if (row._saveTimer) { clearTimeout(row._saveTimer); row._saveTimer = null; }
      saveRow(row);
    }
  }
});

document.getElementById("days").addEventListener("click", function(e) {
  const btn = e.target.closest("button[data-act]");
  if (!btn) return;
  const row = btn.closest(".item-row");
  if (!row) return;
  const dayNo = Number(row.dataset.day);
  const itemId = row.dataset.id;
  const act = btn.dataset.act;
  if (act === "del") {
    if (!window.confirm("确定删除该行程项？")) return;
    editOps([{op: "delete", item_id: itemId}]).then(function() { renderAll(); }).catch(function() {});
  } else if (act === "up" || act === "down") {
    const day = state.days.filter(function(d) { return d.day === dayNo; })[0];
    if (!day) return;
    const idx = day.items.findIndex(function(it) { return it.id === itemId; });
    const target = idx + (act === "up" ? -1 : 1);
    if (idx < 0 || target < 0 || target >= day.items.length) return;
    editOps([{op: "move", item_id: itemId, day: dayNo, index: target}]).then(function() { renderAll(); }).catch(function() {});
  }
});

document.getElementById("days").addEventListener("submit", function(e) {
  const form = e.target;
  if (!form.matches(".add-form")) return;
  e.preventDefault();
  const name = form.querySelector(".a-name").value.trim();
  if (!name) { setStatus("请填写新增项目名称", true); return; }
  const item = {
    name: name,
    category: form.querySelector(".a-cat").value,
    unit: form.querySelector(".a-unit").value.trim() || "项",
    unit_price: Number(form.querySelector(".a-price").value),
    quantity: Number(form.querySelector(".a-qty").value)
  };
  editOps([{op: "add", day: Number(form.dataset.day), item: item}]).then(function() {
    renderAll();
    setStatus("已添加并重算预算。", false);
  }).catch(function() {});
});

async function init() {
  try {
    const data = await api("/api/itinerary");
    state = data.itinerary;
    renderAll();
  } catch (err) {
    await generate();
  }
}
init();
</script>
</body>
</html>
"""


class TravelHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, handler=None, client=None):
        self.itinerary = None
        self.lock = threading.Lock()
        self.client = client or ProviderClient()
        super().__init__(server_address, handler or TravelRequestHandler)

    def get_itinerary(self):
        with self.lock:
            return copy.deepcopy(self.itinerary)

    def set_itinerary(self, itinerary):
        with self.lock:
            self.itinerary = copy.deepcopy(itinerary)


class TravelRequestHandler(BaseHTTPRequestHandler):
    server_version = "TravelWeb/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        if os.environ.get("TRAVEL_WEB_DEBUG"):
            super(TravelRequestHandler, self).log_message(fmt, *args)

    # ---------- 响应辅助 ----------
    def _send(self, status, body, content_type):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _send_json(self, status, payload):
        self._send(status, json.dumps(payload, ensure_ascii=False), "application/json; charset=utf-8")

    def _error(self, status, message):
        self._send_json(status, {"ok": False, "error": message})

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ValueError("Content-Length 非法")
        if length < 0 or length > MAX_BODY_BYTES:
            raise ValueError("请求体过大（上限 1MB）")
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ValueError("请求体不是合法 JSON")
        if not isinstance(data, dict):
            raise ValueError("请求体必须为 JSON 对象")
        return data

    # ---------- 路由 ----------
    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            self._send(200, HTML_PAGE, "text/html; charset=utf-8")
        elif path == "/api/itinerary":
            itinerary = self.server.get_itinerary()
            if itinerary is None:
                self._error(404, "尚未生成行程，请先调用 /api/generate 生成")
            else:
                self._send_json(200, {"ok": True, "itinerary": itinerary})
        elif path == "/api/health":
            self._send_json(200, {"ok": True})
        else:
            self._error(404, "未找到资源：%s" % path)

    def do_POST(self):
        path = urlparse(self.path).path
        if path not in ("/api/generate", "/api/itinerary/edit"):
            self._error(404, "未找到资源：%s" % path)
            return
        try:
            body = self._read_json()
        except ValueError as exc:
            self._error(400, str(exc))
            return

        if path == "/api/generate":
            self._handle_generate(body)
        else:
            self._handle_edit(body)

    def _handle_generate(self, body):
        try:
            parsed = parse_request(body.get("text") or "") if body.get("text") else {}
            origin = body.get("origin") or parsed.get("origin")
            destination = body.get("destination") or parsed.get("destination")
            days = body.get("days") if body.get("days") is not None else parsed.get("days")
            budget = body.get("budget") if body.get("budget") is not None else parsed.get("budget")
            people = body.get("people") if body.get("people") is not None else parsed.get("people")
            itinerary = generate_itinerary(
                origin, destination, days, budget, people,
                start_date=body.get("start_date") or None,
                client=self.server.client,
            )
            self.server.set_itinerary(itinerary)
            self._send_json(200, {"ok": True, "itinerary": itinerary})
        except (ValueError, TypeError) as exc:
            self._error(400, str(exc))

    def _handle_edit(self, body):
        if "ops" in body:
            ops = body["ops"]
        elif "op" in body:
            ops = [body]
        else:
            self._error(400, "缺少 ops 字段")
            return
        with self.server.lock:
            try:
                updated = apply_ops(self.server.itinerary, ops) if self.server.itinerary else None
            except ValueError as exc:
                self._error(400, str(exc))
                return
            if updated is None:
                self._error(400, "尚未生成行程，请先生成后再编辑")
                return
            self.server.itinerary = copy.deepcopy(updated)
        self._send_json(200, {"ok": True, "itinerary": updated})


def create_server(host="127.0.0.1", port=8000, client=None):
    """创建本地旅行规划 HTTP 服务（ThreadingHTTPServer，可注入 ProviderClient）。"""
    return TravelHTTPServer((host, int(port)), handler=TravelRequestHandler, client=client)


def main(argv=None):
    parser = argparse.ArgumentParser(description="一路同行 - 本地旅行规划 Web 服务")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认仅本机 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8000, help="监听端口（默认 8000）")
    args = parser.parse_args(argv)
    server = create_server(args.host, args.port)
    print("旅行规划 Web 服务已启动：http://%s:%d/ （Ctrl+C 退出）" % (args.host, args.port), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()