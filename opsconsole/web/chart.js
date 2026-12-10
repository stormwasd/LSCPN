const series = [
  ["cpu", "CPU", "#7959f2"],
  ["memory", "内存", "#4288ef"],
  ["disk", "磁盘", "#31ad87"],
];
const shortTime = new Intl.DateTimeFormat("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false });
const day = new Intl.DateTimeFormat("zh-CN", { month: "2-digit", day: "2-digit" });

export function attachChart(canvas, history) {
  const ctx = canvas.getContext("2d");
  const heightOf = value => Math.max(0, Math.min(1, Number(value || 0) / 100));
  const { start, end, bucket, points } = history;
  const forecast = Array.isArray(history.forecast) ? history.forecast : [];
  const allPoints = [
    ...points.map(p => ({ ...p, predicted: false })),
    ...forecast.map(p => ({ ...p, predicted: true })),
  ];
  const fullEnd = forecast.length ? Math.max(end, forecast.at(-1).ts) : end;
  let hovered = -1;
  const span = Math.max(bucket, fullEnd - start);
  const fmt = span > 26 * 3600 ? day : shortTime;

  function draw() {
    if (!canvas.isConnected) return;
    const { width, height } = canvas.getBoundingClientRect();
    if (!width || !height) return;
    const dpr = Math.min(devicePixelRatio || 1, 3);
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const left = 41, right = width - 10, top = 14, bottom = height - 24;
    const x = time => left + (right - left) * (time - start) / span;
    const y = value => bottom - (bottom - top) * heightOf(value);

    // Subtle forecast region tint on the right side
    if (forecast.length && points.length) {
      const splitX = x(points.at(-1).ts);
      ctx.fillStyle = "#f4f1ff88";
      ctx.fillRect(splitX, top, Math.max(0, right - splitX), bottom - top);
    }

    ctx.font = "10px Inter, 'Segoe UI', sans-serif";
    ctx.fillStyle = "#687289";
    ctx.strokeStyle = "#e9ecf5";
    ctx.lineWidth = 1;
    for (let level = 0; level <= 100; level += 25) {
      const yy = y(level);
      ctx.beginPath();
      ctx.moveTo(left, yy);
      ctx.lineTo(right, yy);
      ctx.stroke();
      ctx.textAlign = "right";
      ctx.textBaseline = "middle";
      ctx.fillText(`${level}%`, left - 8, yy);
    }

    // 85% high-load reference line
    ctx.save();
    ctx.strokeStyle = "#e8789044";
    ctx.setLineDash([3, 3]);
    ctx.beginPath();
    ctx.moveTo(left, y(85));
    ctx.lineTo(right, y(85));
    ctx.stroke();
    ctx.restore();

    const divisions = width < 430 ? 4 : 6;
    ctx.fillStyle = "#687289";
    for (let i = 0; i <= divisions; i++) {
      ctx.textAlign = i === 0 ? "left" : i === divisions ? "right" : "center";
      const ts = start + span * i / divisions;
      ctx.fillText(fmt.format(ts * 1000), x(ts), height - 8);
    }

    // Historical curves
    for (const [key, , color] of series) {
      const groups = [];
      for (const point of points) {
        if (!groups.length || point.ts - groups.at(-1).at(-1).ts > bucket * 1.01) groups.push([]);
        groups.at(-1).push(point);
      }
      for (const group of groups) {
        ctx.strokeStyle = color;
        ctx.fillStyle = color;
        ctx.lineWidth = 2;
        ctx.lineJoin = "round";
        ctx.lineCap = "round";
        if (group.length === 1) {
          ctx.beginPath();
          ctx.arc(x(group[0].ts), y(group[0][key]), 3, 0, 2 * Math.PI);
          ctx.fill();
          continue;
        }
        const trace = () => {
          ctx.beginPath();
          group.forEach((point, i) => i ? ctx.lineTo(x(point.ts), y(point[key])) : ctx.moveTo(x(point.ts), y(point[key])));
        };
        if (key === "cpu") {
          trace();
          ctx.lineTo(x(group.at(-1).ts), bottom);
          ctx.lineTo(x(group[0].ts), bottom);
          ctx.closePath();
          const gradient = ctx.createLinearGradient(0, top, 0, bottom);
          gradient.addColorStop(0, "#7959f221");
          gradient.addColorStop(1, "#7959f204");
          ctx.fillStyle = gradient;
          ctx.fill();
        }
        trace();
        ctx.stroke();
      }
    }

    // Forecast confidence band + dashed curves
    if (forecast.length && points.length) {
      const anchor = points.at(-1);
      const splitX = x(anchor.ts);

      // Confidence band for CPU
      ctx.save();
      ctx.beginPath();
      ctx.moveTo(splitX, y(anchor.cpu));
      forecast.forEach(pt => ctx.lineTo(x(pt.ts), y(pt.cpu_high ?? pt.cpu)));
      for (let i = forecast.length - 1; i >= 0; i--) {
        ctx.lineTo(x(forecast[i].ts), y(forecast[i].cpu_low ?? forecast[i].cpu));
      }
      ctx.closePath();
      ctx.fillStyle = "#7959f21f";
      ctx.fill();

      // Divider line
      ctx.strokeStyle = "#8a70f088";
      ctx.lineWidth = 1;
      ctx.setLineDash([4, 3]);
      ctx.beginPath();
      ctx.moveTo(splitX, top);
      ctx.lineTo(splitX, bottom);
      ctx.stroke();
      ctx.fillStyle = "#5c43c7";
      ctx.textAlign = splitX + 64 < right ? "left" : "right";
      ctx.textBaseline = "top";
      ctx.fillText("态势预测 →", splitX + (splitX + 64 < right ? 6 : -6), top + 2);

      // Dashed forecast lines
      ctx.setLineDash([5, 4]);
      ctx.lineWidth = 2;
      for (const [key, , color] of series) {
        ctx.strokeStyle = color;
        ctx.beginPath();
        ctx.moveTo(splitX, y(anchor[key]));
        forecast.forEach(pt => ctx.lineTo(x(pt.ts), y(pt[key])));
        ctx.stroke();
      }
      ctx.restore();
    }

    if (hovered < 0 || !allPoints[hovered]) return;
    const selected = allPoints[hovered];
    const xx = x(selected.ts);
    ctx.strokeStyle = "#a59ac9";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(xx, top);
    ctx.lineTo(xx, bottom);
    ctx.stroke();
    const details = series.map(([key, label]) => `${label} ${selected[key]}%`);
    const title = (selected.predicted ? "预测 · " : "") + shortTime.format(selected.ts * 1000);
    const tooltip = [title, ...details];
    const boxWidth = selected.predicted ? 114 : 98, boxHeight = 69;
    const atX = xx + boxWidth + 8 < right ? xx + 8 : Math.max(left, xx - boxWidth - 8);
    ctx.fillStyle = "#25213b";
    ctx.beginPath();
    ctx.roundRect(atX, top + 5, boxWidth, boxHeight, 6);
    ctx.fill();
    ctx.fillStyle = "#fff";
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    tooltip.forEach((line, i) => ctx.fillText(line, atX + 8, top + 16 + i * 15));
    canvas.setAttribute("aria-label", tooltip.join("，"));
  }

  const observer = new ResizeObserver(draw);
  observer.observe(canvas);
  canvas.onpointermove = event => {
    if (!allPoints.length) return;
    const fraction = (event.offsetX - 41) / Math.max(1, canvas.clientWidth - 51);
    const time = start + span * fraction;
    hovered = allPoints.reduce((best, point, index) =>
      Math.abs(point.ts - time) < Math.abs(allPoints[best].ts - time) ? index : best, 0);
    draw();
  };
  canvas.onpointerleave = () => { hovered = -1; draw(); };
  canvas.onkeydown = event => {
    if (!allPoints.length || !["ArrowLeft", "ArrowRight"].includes(event.key)) return;
    event.preventDefault();
    hovered = Math.max(0, Math.min(allPoints.length - 1, hovered + (event.key === "ArrowLeft" ? -1 : 1)));
    draw();
  };
  draw();
  return () => observer.disconnect();
}
