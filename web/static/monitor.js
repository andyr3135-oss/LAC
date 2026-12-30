(() => {
  const monitor = document.querySelector("[data-monitor]");
  const canvas = monitor.querySelector("[data-monitor-canvas]");
  const context = canvas.getContext("2d");
  if (!context) return;

  const plot = canvas.parentElement;
  const status = document.querySelector("[data-monitor-status]");
  const statusText = status.querySelector("[data-monitor-status-text]");
  const announcement = document.querySelector("[data-monitor-announcement]");
  const chartAnnouncement = monitor.querySelector("[data-chart-announcement]");
  const message = monitor.querySelector("[data-monitor-message]");
  const controls = monitor.querySelector("[data-monitor-controls]");
  const toggle = monitor.querySelector("[data-monitor-toggle]");
  const tabs = [...monitor.querySelectorAll("[data-chart]")];
  const swatches = [...monitor.querySelectorAll("[data-series]")];
  const memoryMeter = monitor.querySelector("#memory-meter");
  const clock = document.querySelector("[data-vm-clock]");
  const metrics = Object.fromEntries([...document.querySelectorAll("[data-metric]")]
    .map(element => [element.dataset.metric, element]));
  const samples = [];
  const series = {
    resources: [
      { key: "cpu", label: "CPU" },
      { key: "memory", label: "메모리" },
      { key: "disk", label: "루트 디스크" },
    ],
    network: [
      { key: "received", label: "수신" },
      { key: "sent", label: "송신" },
    ],
  };
  const interval = 5;
  const history = 60;
  let selected = "resources";
  let running = true;
  let busy = false;
  let previous = null;
  let interrupted = false;
  let timer;
  let pointer = null;
  let keyboardIndex = null;

  function setStatus(state, label) {
    if (status.dataset.state !== state) announcement.textContent = label;
    status.dataset.state = state;
    statusText.textContent = label;
  }

  function renderLegend(point) {
    for (const [index, swatch] of swatches.entries()) {
      const line = series[selected][index];
      swatch.hidden = !line;
      if (!line) continue;
      swatch.querySelector("[data-series-label]").textContent = line.label;
      const value = point?.[line.key];
      swatch.querySelector("[data-series-value]").textContent = selected === "network"
        ? bytes(value, true) : percent(value);
    }
  }

  function bytes(value, perSecond = false) {
    if (!Number.isFinite(value)) return "—";
    const units = ["B", "KiB", "MiB", "GiB", "TiB"];
    const scale = value > 0 ? Math.min(units.length - 1, Math.max(0, Math.floor(Math.log(value) / Math.log(1024)))) : 0;
    const number = (value / 1024 ** scale).toLocaleString("ko-KR", { maximumFractionDigits: scale ? 1 : 0 });
    return `${number} ${units[scale]}${perSecond ? "/초" : ""}`;
  }

  function percent(value) {
    return Number.isFinite(value) ? `${value.toFixed(1)}%` : "—";
  }

  function uptime(seconds) {
    if (!Number.isFinite(seconds)) return "—";
    const hours = Math.floor(seconds / 3600) % 24;
    const minutes = Math.floor(seconds / 60) % 60;
    const time = [hours, minutes, seconds % 60].map(part => String(part).padStart(2, "0")).join(":");
    return `${Math.floor(seconds / 86400)}일 ${time}`;
  }

  function reading(sample) {
    const point = {
      time: sample.time, clock: sample.clock, gap: interrupted, cpu: null, memory: sample.memory?.percent ?? null,
      disk: sample.disk?.percent ?? null, received: null, sent: null,
    };
    const elapsed = previous ? sample.time - previous.time : 0;
    if (!interrupted && elapsed > 0 && elapsed <= interval * 2.5) {
      if (sample.cpu && previous.cpu) {
        const total = sample.cpu.total - previous.cpu.total;
        const idle = sample.cpu.idle - previous.cpu.idle;
        if (total > 0 && idle >= 0 && idle <= total) point.cpu = 100 * (total - idle) / total;
      }
      if (sample.network && previous.network) {
        for (const key of ["received", "sent"]) {
          const delta = sample.network[key] - previous.network[key];
          if (delta >= 0) point[key] = delta / elapsed;
        }
      }
    }
    return point;
  }

  function renderMetrics(sample, point) {
    for (const ring of monitor.querySelectorAll(".resource-ring")) {
      const value = point[ring.parentElement.dataset.resource];
      ring.toggleAttribute("hidden", !Number.isFinite(value));
      ring.lastElementChild.setAttribute("stroke-dasharray", (value ?? 0) + " 100");
    }
    metrics.cpu.textContent = percent(point.cpu);
    metrics.cpu.title = sample.cpu ? "" : "CPU 카운터를 조회할 수 없습니다.";
    metrics.load.textContent = Number.isFinite(sample.load) ? sample.load.toFixed(2) : "—";
    metrics.uptime.textContent = uptime(sample.uptime);
    metrics.swap.textContent = sample.swap
      ? `${bytes(sample.swap.used * 1024)} / ${bytes(sample.swap.total * 1024)}` : "—";
    metrics.memory.textContent = percent(point.memory);
    metrics["memory-description"].textContent = sample.memory
      ? `${bytes(sample.memory.used * 1024)} / ${bytes(sample.memory.total * 1024)}` : "조회할 수 없음";
    metrics.disk.textContent = percent(sample.disk?.percent);
    metrics["disk-description"].textContent = sample.disk
      ? `${bytes(sample.disk.available)} 사용 가능` : "조회할 수 없음";
    metrics.network.textContent = point.received === null || point.sent === null
      ? "—" : bytes(point.received + point.sent, true);
    let networkDescription = "연속 측정 후 전송률 표시";
    if (!sample.network) networkDescription = "네트워크 카운터를 조회할 수 없음";
    else if (point.received !== null && point.sent !== null) {
      networkDescription = `수신 ${bytes(point.received, true)} · 송신 ${bytes(point.sent, true)}`;
    }
    metrics["network-description"].textContent = networkDescription;

    memoryMeter.hidden = !Number.isFinite(point.memory);
    memoryMeter.value = point.memory ?? 0;
    monitor.querySelector("[data-memory-used]").textContent = sample.memory ? bytes(sample.memory.used * 1024) : "—";
    monitor.querySelector("[data-memory-available]").textContent = sample.memory
      ? bytes((sample.memory.total - sample.memory.used) * 1024) : "—";
    clock.textContent = sample.clock;
  }

  function plotScale(lines) {
    if (selected === "resources") return 100;
    const values = samples.flatMap(point => lines.map(line => point[line.key] ?? 0));
    const peak = Math.max(4, ...values);
    const unit = 10 ** Math.floor(Math.log10(peak));
    return Math.ceil(peak / unit) * unit;
  }

  function draw() {
    const width = plot.clientWidth;
    const height = plot.clientHeight;
    if (width < 110 || height < 80) return;
    const scale = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(height * scale);
    context.setTransform(scale, 0, 0, scale, 0, 0);
    const palette = getComputedStyle(plot);
    const traceColors = swatches.map(swatch => getComputedStyle(swatch, "::before").backgroundColor);
    const lines = series[selected];
    const left = selected === "network" ? 100 : 50;
    const right = width - 10;
    const top = 12;
    const bottom = height - 25;
    const last = samples.at(-1)?.time ?? 0;
    const elapsed = last - (samples[0]?.time ?? last);
    const duration = Math.min(history, Math.max(3, Math.ceil(elapsed / 3) * 3));
    const start = last - duration;
    const max = plotScale(lines);
    const x = time => left + (time - start) / duration * (right - left);
    const y = value => bottom - value / max * (bottom - top);
    const valueLabel = value => selected === "network" ? bytes(value, true) : percent(value).replace(".0", "");

    context.font = "13px Pretendard, \"Noto Sans CJK KR\", system-ui, sans-serif";
    context.textBaseline = "middle";
    context.strokeStyle = palette.borderTopColor;
    context.fillStyle = palette.color;
    context.lineWidth = 1;
    context.textAlign = "right";
    for (let step = 0; step <= 4; step += 1) {
      const value = max * step / 4;
      const position = y(value);
      context.beginPath();
      context.moveTo(left, position);
      context.lineTo(right, position);
      context.stroke();
      context.fillText(valueLabel(value), left - 8, position);
    }
    context.textAlign = "center";
    for (let index = 0; index <= 3; index += 1) {
      const offset = duration * (3 - index) / 3;
      const position = x(last - offset);
      context.beginPath();
      context.moveTo(position, top);
      context.lineTo(position, bottom);
      context.stroke();
      context.textAlign = index === 3 ? "right" : "center";
      context.fillText(index === 3 ? "최근" : `−${Math.round(offset)}초`, position, height - 10);
    }

    const points = samples.filter(point => point.time >= start);
    const primary = lines[0].key;
    const shade = context.createLinearGradient(0, top, 0, bottom);
    shade.addColorStop(0, traceColors[0]);
    shade.addColorStop(1, "transparent");
    context.save();
    context.globalAlpha = 0.16;
    context.fillStyle = shade;
    for (let i = 1; i < points.length; i += 1) {
      const before = points[i - 1];
      const after = points[i];
      if (after.gap || !Number.isFinite(before[primary]) || !Number.isFinite(after[primary])
          || after.time - before.time > interval * 2.5) continue;
      context.beginPath();
      context.moveTo(x(before.time), bottom);
      context.lineTo(x(before.time), y(before[primary]));
      context.lineTo(x(after.time), y(after[primary]));
      context.lineTo(x(after.time), bottom);
      context.fill();
    }
    context.restore();
    let havePoints = false;
    for (const [index, { key }] of lines.entries()) {
      context.strokeStyle = context.fillStyle = traceColors[index];
      context.lineWidth = 2;
      context.setLineDash([[], [5, 3], [2, 3]][index]);
      context.beginPath();
      let prior = null;
      for (const point of points) {
        if (!Number.isFinite(point[key])) {
          prior = null;
          continue;
        }
        havePoints = true;
        if (!point.gap && prior !== null && point.time - prior <= interval * 2.5) {
          context.lineTo(x(point.time), y(point[key]));
        } else {
          context.moveTo(x(point.time), y(point[key]));
        }
        prior = point.time;
      }
      context.stroke();
      const latest = points.at(-1);
      if (Number.isFinite(latest?.[key])) {
        context.beginPath();
        context.arc(x(latest.time), y(latest[key]), 3, 0, Math.PI * 2);
        context.fill();
      }
    }
    context.setLineDash([]);
    message.hidden = havePoints;
    if (!havePoints && samples.length) {
      message.textContent = selected === "network" ? "네트워크 전송률은 연속 측정 후 표시됩니다." : "표시할 자원 측정값이 없습니다.";
    }
    const hovered = pointer !== null && havePoints && pointer >= left && pointer <= right
      ? samples.reduce((nearest, item) =>
        Math.abs(x(item.time) - pointer) < Math.abs(x(nearest.time) - pointer) ? item : nearest)
      : null;
    const point = hovered ?? samples[keyboardIndex];
    renderLegend(point ?? samples.at(-1));
    if (point) {
      context.strokeStyle = palette.outlineColor;
      context.lineWidth = 1;
      context.beginPath();
      context.moveTo(x(point.time), top);
      context.lineTo(x(point.time), bottom);
      context.stroke();
      for (const [index, item] of lines.entries()) {
        if (Number.isFinite(point[item.key])) {
          context.fillStyle = traceColors[index];
          context.beginPath();
          context.arc(x(point.time), y(point[item.key]), 4, 0, Math.PI * 2);
          context.fill();
        }
      }
    }
  }

  function schedule(seconds = interval) {
    window.clearTimeout(timer);
    if (running && !document.hidden) timer = window.setTimeout(refresh, seconds * 1000);
  }

  async function refresh() {
    if (busy) return;
    busy = true;
    window.clearTimeout(timer);
    const abort = new AbortController();
    const deadline = window.setTimeout(() => abort.abort(), 4000);
    let delay = interval;
    try {
      const response = await fetch(monitor.dataset.monitor, {
        mode: "same-origin", cache: "no-store", signal: abort.signal,
      });
      if (!response.ok) {
        interrupted = true;
        setStatus(response.status === 403 ? "denied" : "error",
          (response.status === 401 ? "로그인 세션 만료" : response.status === 403 ? "조회 권한 부족" : "측정 요청 실패") +
          (previous ? ` · 마지막 갱신 ${previous.clock}` : ""));
        if (!previous) message.textContent = statusText.textContent;
        return;
      }
      const sample = await response.json();
      if (!Number.isFinite(sample.time)) throw new Error("측정 시각 오류");
      if (previous && sample.time <= previous.time) {
        samples.length = 0;
        keyboardIndex = null;
        interrupted = true;
      }
      const point = reading(sample);
      if (!previous || interrupted) delay = 1;
      interrupted = false;
      previous = sample;
      samples.push(point);
      while (samples.length > 61 || samples[0].time < sample.time - history) {
        samples.shift();
        if (keyboardIndex !== null) keyboardIndex = Math.max(0, keyboardIndex - 1);
      }
      renderMetrics(sample, point);
      const available = [sample.cpu, sample.memory, sample.disk, sample.network].filter(Boolean).length;
      if (!running) setStatus("neutral", `갱신 일시 정지 · ${sample.clock}`);
      else if (!available) setStatus("unavailable", `자원 데이터 없음 · ${sample.clock}`);
      else if (available < 4) setStatus("warning", `일부 자원 조회 불가 · ${sample.clock}`);
      else setStatus("ok", `실시간 · ${sample.clock} 갱신`);
      draw();
    } catch (error) {
      interrupted = true;
      const disconnected = !navigator.onLine || error instanceof TypeError;
      const label = disconnected ? "연결 끊김" : error.name === "AbortError" ? "측정 시간 초과" : "측정 응답 오류";
      setStatus(disconnected ? "unavailable" : "error", label + (previous ? ` · 마지막 갱신 ${previous.clock}` : ""));
      if (!previous) message.textContent = label;
    } finally {
      window.clearTimeout(deadline);
      busy = false;
      schedule(delay);
    }
  }

  for (const button of tabs) {
    button.addEventListener("click", () => {
      selected = button.dataset.chart;
      for (const tab of tabs) tab.setAttribute("aria-pressed", String(tab === button));
      canvas.setAttribute("aria-label", series[selected].map(item => item.label).join(" 및 ") + " 실시간 추이");
      pointer = null;
      keyboardIndex = null;
      draw();
    });
  }

  toggle.addEventListener("click", () => {
    running = !running;
    toggle.textContent = running ? "일시 정지" : "재개";
    if (running) refresh();
    else {
      window.clearTimeout(timer);
      setStatus("neutral", previous ? `갱신 일시 정지 · ${previous.clock}` : "갱신 일시 정지");
    }
  });
  async function refreshShift() {
    const panel = monitor.querySelector("[data-shift-panel]");
    const clock = panel.querySelector("time");
    if (panel.hasAttribute("aria-busy")) return;
    const abort = new AbortController();
    const deadline = window.setTimeout(() => abort.abort(), 8000);
    panel.setAttribute("aria-busy", "true");
    try {
      const response = await fetch(panel.querySelector("[download]").href, {
        mode: "same-origin", cache: "no-store", signal: abort.signal,
      });
      if (!response.ok) throw new Error("점검 조회 실패");
      const report = await response.json();
      const fields = [...panel.querySelectorAll("[data-shift]")];
      // Keep the previous snapshot intact if any count or its timestamp is missing.
      if (typeof report.observed_at !== "string" || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:/.test(report.observed_at)
          || !Number.isFinite(Date.parse(report.observed_at)) || !fields.every(field => {
            const count = report[field.dataset.shift];
            return count === null || (Number.isSafeInteger(count) && count >= 0);
          })) throw new Error("점검 응답 오류");
      for (const field of fields) {
        const count = report[field.dataset.shift];
        field.textContent = count ?? "조회 불가";
        field.dataset.alert = count > 0 ? "yes" : "no";
      }
      clock.dateTime = report.observed_at;
      clock.textContent = report.observed_at.slice(11, 16) + " 기준";
      delete clock.dataset.state;
    } catch (error) {
      const reason = error.name === "AbortError" ? "시간 초과" : "갱신 실패";
      clock.dataset.state = "error";
      clock.textContent = reason + " · " + clock.dateTime.slice(11, 16) + " 기준";
    } finally {
      window.clearTimeout(deadline);
      panel.removeAttribute("aria-busy");
    }
  }
  document.querySelector("[data-monitor-refresh]").addEventListener("click", event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    refreshShift();
    refresh();
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) window.clearTimeout(timer);
    else if (running) refresh();
  });
  canvas.addEventListener("pointermove", event => {
    keyboardIndex = null;
    pointer = event.offsetX;
    draw();
  });
  canvas.addEventListener("pointerleave", () => {
    pointer = null;
    draw();
  });
  canvas.tabIndex = 0;
  canvas.addEventListener("keydown", event => {
    if (!samples.length || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    pointer = null;
    const last = samples.length - 1;
    const index = keyboardIndex ?? last;
    keyboardIndex = { ArrowLeft: Math.max(0, index - 1), ArrowRight: Math.min(last, index + 1), Home: 0, End: last }[event.key];
    draw();
    const point = samples[keyboardIndex];
    const values = swatches.filter(swatch => !swatch.hidden).map(swatch => swatch.textContent.trim().replace(/\s+/g, " "));
    chartAnnouncement.textContent = `${point.clock} · ${values.join(" · ")}`;
  });
  canvas.addEventListener("blur", () => {
    keyboardIndex = null;
    draw();
  });
  new ResizeObserver(draw).observe(plot);
  new MutationObserver(draw).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  controls.hidden = false;
  renderLegend();
  refresh();
})();
