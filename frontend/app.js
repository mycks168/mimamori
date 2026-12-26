(() => {
  "use strict";

  const CONFIG = window.MIMAMORI_CONFIG || {};
  const API_TOKEN = CONFIG.apiToken || "";
  const AUTO_REFRESH_MS = 60000;

  /**
   * Bearer 認証付きで JSON API を呼び出す。
   */
  async function apiFetch(path, options = {}) {
    const res = await fetch(path, {
      ...options,
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${API_TOKEN}`,
        ...(options.headers || {}),
      },
      cache: "no-store",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || `HTTP ${res.status}`);
    }
    return data;
  }

  /**
   * UTC ISO 日時文字列をローカル表示へ整形する。
   */
  function formatLocalTime(isoUtc) {
    if (!isoUtc) return "-";
    const dt = new Date(isoUtc);
    return dt.toLocaleString("ja-JP", {
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  /**
   * 状態サマリーカードを描画する。
   */
  function renderStatus(data) {
    const badge = document.getElementById("status-badge");
    const isWarn = data.status === "warning";
    badge.textContent = isWarn ? "要注意（無反応）" : "正常";
    badge.className = `status-value ${isWarn ? "is-warning" : "is-ok"}`;
    document.getElementById("status-sub").textContent =
      data.hours_since_last_activity !== null ? `最終反応から ${data.hours_since_last_activity} 時間経過` : "イベント未記録";

    document.getElementById("last-activity").textContent = formatLocalTime(data.last_activity_at_utc);
    document.getElementById("last-activity-detail").textContent = data.last_activity_label || "まだ記録がありません";
    document.getElementById("today-count").textContent = `${data.today_event_count} 件`;

    const tempEl = document.getElementById("latest-temp");
    const tempMetaEl = document.getElementById("latest-temp-meta");
    if (data.latest_temperature) {
      const temp = data.latest_temperature;
      const hum = temp.humidity_pct !== null ? ` / ${temp.humidity_pct}%` : "";
      tempEl.textContent = `${temp.temperature_c.toFixed(1)}℃${hum}`;
      tempMetaEl.textContent = `${temp.device_label} (${formatLocalTime(temp.recorded_at_utc)})`;
    } else {
      tempEl.textContent = "-";
      tempMetaEl.textContent = "温湿度データなし";
    }

    renderDeviceStatuses(data.device_statuses || []);
    renderAlerts(data.recent_alerts || []);
  }

  /**
   * センサーごとの最新明るさ・電池残量カードを描画する。
   */
  function renderDeviceStatuses(items) {
    const grid = document.getElementById("device-status-grid");
    document.getElementById("device-status-count").textContent = `${items.length} 台`;
    grid.replaceChildren();
    if (!items.length) {
      renderEmptyState(grid, "センサー状態はまだ取得されていません。");
      return;
    }
    const brightnessMap = { bright: "明るい", dim: "暗い" };
    for (const item of items) {
      const tile = document.createElement("div");
      tile.className = "device-tile";
      const name = document.createElement("strong");
      name.textContent = item.device_label;
      const meta = document.createElement("div");
      meta.className = "device-meta";
      const bright = document.createElement("span");
      bright.textContent = `明るさ: ${brightnessMap[item.brightness] || item.brightness || "-"}`;
      const battery = document.createElement("span");
      const isLow = item.battery_pct !== null && item.battery_pct <= 20;
      battery.className = isLow ? "badge-warn" : "";
      battery.textContent = `電池: ${item.battery_pct !== null ? `${item.battery_pct}%` : "-"}`;
      meta.append(bright, battery);
      tile.append(name, meta);
      grid.appendChild(tile);
    }
  }

  /**
   * 室温推移を軽量 SVG 折れ線グラフで描画する。
   */
  function renderTemperatureChart(items) {
    const box = document.getElementById("temp-chart");
    const rangeLabel = document.getElementById("temp-range-label");
    box.replaceChildren();
    if (!items.length) {
      rangeLabel.textContent = "";
      box.textContent = "指定期間の温湿度データはまだありません。";
      return;
    }

    const temps = items.map((item) => item.temperature_c);
    const minVal = Math.floor(Math.min(...temps) - 1);
    const maxVal = Math.ceil(Math.max(...temps) + 1);
    const span = Math.max(1, maxVal - minVal);
    rangeLabel.textContent = `最低 ${Math.min(...temps).toFixed(1)}℃ / 最高 ${Math.max(...temps).toFixed(1)}℃（${items.length}点）`;

    const width = 800;
    const height = 200;
    const padX = 44;
    const padY = 20;
    const innerW = width - padX * 2;
    const innerH = height - padY * 2;

    const coords = items.map((item, idx) => {
      const ratioX = items.length === 1 ? 0.5 : idx / (items.length - 1);
      const x = padX + ratioX * innerW;
      const y = padY + (1 - (item.temperature_c - minVal) / span) * innerH;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });

    const svgNs = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(svgNs, "svg");
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);

    const gridTop = document.createElementNS(svgNs, "text");
    gridTop.setAttribute("x", "6");
    gridTop.setAttribute("y", String(padY + 4));
    gridTop.setAttribute("fill", "#8f9bb0");
    gridTop.setAttribute("font-size", "12");
    gridTop.textContent = `${maxVal}℃`;

    const gridBottom = document.createElementNS(svgNs, "text");
    gridBottom.setAttribute("x", "6");
    gridBottom.setAttribute("y", String(height - padY));
    gridBottom.setAttribute("fill", "#8f9bb0");
    gridBottom.setAttribute("font-size", "12");
    gridBottom.textContent = `${minVal}℃`;

    const line = document.createElementNS(svgNs, "polyline");
    line.setAttribute("fill", "none");
    line.setAttribute("stroke", "#3b82f6");
    line.setAttribute("stroke-width", "3");
    line.setAttribute("points", coords.join(" "));

    svg.append(gridTop, gridBottom, line);
    box.appendChild(svg);
  }

  /**
   * リスト領域に空状態メッセージを描画する。
   */
  function renderEmptyState(listEl, text) {
    const empty = document.createElement("div");
    empty.className = "muted";
    empty.textContent = text;
    listEl.appendChild(empty);
  }

  /**
   * 活動イベントタイムラインを描画する。
   */
  function renderEvents(items) {
    const list = document.getElementById("event-list");
    document.getElementById("event-count-label").textContent = `${items.length} 件`;
    list.replaceChildren();
    if (!items.length) {
      renderEmptyState(list, "指定期間のイベントはありません。");
      return;
    }
    for (const item of items) {
      const row = document.createElement("div");
      row.className = "row-item";
      const top = document.createElement("div");
      top.className = "row-top";
      const left = document.createElement("span");
      left.textContent = `${item.device_label} — ${item.detail}`;
      const right = document.createElement("span");
      right.className = "muted";
      right.textContent = formatLocalTime(item.recorded_at_utc);
      top.append(left, right);
      row.appendChild(top);
      list.appendChild(row);
    }
  }

  /**
   * 直近アラート履歴を描画する。
   */
  function renderAlerts(items) {
    const list = document.getElementById("alert-list");
    list.replaceChildren();
    if (!items.length) {
      renderEmptyState(list, "通知履歴はまだありません。");
      return;
    }
    for (const item of items) {
      const row = document.createElement("div");
      row.className = "row-item";
      const top = document.createElement("div");
      top.className = "row-top";
      const title = document.createElement("span");
      title.className = item.severity === "info" ? "badge-info" : "badge-warn";
      title.textContent = item.title;
      const time = document.createElement("span");
      time.className = "muted";
      time.textContent = formatLocalTime(item.sent_at_utc);
      top.append(title, time);

      const body = document.createElement("div");
      body.className = "muted";
      body.textContent = item.message;
      row.append(top, body);
      list.appendChild(row);
    }
  }

  /**
   * 全データを再取得して画面を更新する。
   */
  async function refreshAll() {
    const hours = Number.parseInt(document.getElementById("hours-select").value, 10) || 24;
    const statusEl = document.getElementById("action-status");
    try {
      const [status, events, temps] = await Promise.all([
        apiFetch("/api/status"),
        apiFetch(`/api/events?hours=${hours}&limit=100`),
        apiFetch(`/api/temperatures?hours=${hours}`),
      ]);
      renderStatus(status);
      renderEvents(events.items || []);
      renderTemperatureChart(temps.items || []);
      statusEl.textContent = `最終更新: ${new Date().toLocaleTimeString("ja-JP")}`;
    } catch (err) {
      statusEl.textContent = `取得エラー: ${err.message}`;
    }
  }

  document.getElementById("refresh-btn").addEventListener("click", refreshAll);
  document.getElementById("hours-select").addEventListener("change", refreshAll);
  document.getElementById("check-btn").addEventListener("click", async () => {
    const statusEl = document.getElementById("action-status");
    statusEl.textContent = "判定実行中...";
    try {
      const res = await apiFetch("/api/checks/run", { method: "POST" });
      statusEl.textContent = `温湿度 ${res.polled_temperatures}件 / 通知 ${res.triggered_alerts.length}件`;
      await refreshAll();
    } catch (err) {
      statusEl.textContent = `判定エラー: ${err.message}`;
    }
  });

  refreshAll();
  setInterval(refreshAll, AUTO_REFRESH_MS);
})();
