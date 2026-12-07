export type ScheduleMode = "interval" | "daily" | "weekly" | "custom";

export interface ParsedCronPreset {
  mode: ScheduleMode;
  intervalHours: number;
  timeHHMM: string;
  weekdays: number[];
  rawCron: string;
}

export const INTERVAL_HOURS_OPTIONS = [
  { hours: 2, label: "每 2 小时", desc: "高频追踪（注意额度）" },
  { hours: 4, label: "每 4 小时", desc: "实时性较高" },
  { hours: 6, label: "每 6 小时", desc: "一天约 4 次" },
  { hours: 8, label: "每 8 小时", desc: "一天约 3 次" },
  { hours: 12, label: "每 12 小时", desc: "早晚各 1 次" },
];

export const WEEKDAY_OPTIONS = [
  { value: 1, label: "周一" },
  { value: 2, label: "周二" },
  { value: 3, label: "周三" },
  { value: 4, label: "周四" },
  { value: 5, label: "周五" },
  { value: 6, label: "周六" },
  { value: 0, label: "周日" },
];

export const TIMEZONE_OPTIONS = [
  { value: "Asia/Shanghai", label: "北京时间 (Asia/Shanghai)" },
  { value: "Asia/Tokyo", label: "东京时间 (Asia/Tokyo)" },
  { value: "UTC", label: "世界协调时 (UTC)" },
  { value: "America/Los_Angeles", label: "美西太平洋 (America/Los_Angeles)" },
  { value: "America/New_York", label: "美东纽约 (America/New_York)" },
  { value: "Europe/London", label: "伦敦时间 (Europe/London)" },
];

const WEEKDAY_NAME_MAP: Record<string, string> = {
  "0": "日",
  "7": "日",
  "1": "一",
  "2": "二",
  "3": "三",
  "4": "四",
  "5": "五",
  "6": "六",
};

function pad2(n: number): string {
  return String(n).padStart(2, "0");
}

function parseWeekdayList(field: string): number[] | null {
  const parts = field.split(",").map((s) => s.trim()).filter(Boolean);
  if (parts.length === 0) return null;
  const result: number[] = [];
  for (const p of parts) {
    if (!/^[0-7]$/.test(p)) return null;
    const val = p === "7" ? 0 : Number(p);
    if (!result.includes(val)) result.push(val);
  }
  return result;
}

export function parseCronToPreset(cron: string): ParsedCronPreset {
  const clean = (cron || "").trim().replace(/\s+/g, " ");
  const parts = clean.split(" ");
  if (parts.length !== 5) {
    return {
      mode: "custom",
      intervalHours: 6,
      timeHHMM: "07:30",
      weekdays: [1, 3, 5],
      rawCron: clean || "30 7 * * *",
    };
  }

  const [min, hour, dom, mon, dow] = parts;

  // 1) 按小时间隔：0 */N * * * 或 0 */N（只认整点间隔）
  const intervalMatch = /^\*\/(\d+)$/.exec(hour);
  if (
    min === "0" &&
    intervalMatch &&
    dom === "*" &&
    mon === "*" &&
    dow === "*"
  ) {
    const hrs = Number(intervalMatch[1]);
    if ([2, 4, 6, 8, 12].includes(hrs)) {
      return {
        mode: "interval",
        intervalHours: hrs,
        timeHHMM: "07:30",
        weekdays: [1, 3, 5],
        rawCron: clean,
      };
    }
  }

  // 2) 每天固定时间：M H * * *
  if (/^\d{1,2}$/.test(min) && /^\d{1,2}$/.test(hour) && dom === "*" && mon === "*") {
    const mNum = Number(min);
    const hNum = Number(hour);
    if (mNum >= 0 && mNum <= 59 && hNum >= 0 && hNum <= 23) {
      const hhmm = `${pad2(hNum)}:${pad2(mNum)}`;
      if (dow === "*") {
        return {
          mode: "daily",
          intervalHours: 6,
          timeHHMM: hhmm,
          weekdays: [1, 3, 5],
          rawCron: clean,
        };
      }
      const days = parseWeekdayList(dow);
      if (days && days.length > 0) {
        return {
          mode: "weekly",
          intervalHours: 6,
          timeHHMM: hhmm,
          weekdays: days,
          rawCron: clean,
        };
      }
    }
  }

  return {
    mode: "custom",
    intervalHours: 6,
    timeHHMM: "07:30",
    weekdays: [1, 3, 5],
    rawCron: clean,
  };
}

export function buildCronFromPreset(opts: {
  mode: ScheduleMode;
  intervalHours: number;
  timeHHMM: string;
  weekdays: number[];
  rawCron: string;
}): string {
  if (opts.mode === "interval") {
    const hrs = Math.max(1, Math.min(23, Math.floor(opts.intervalHours || 6)));
    return `0 */${hrs} * * *`;
  }
  const [hhStr, mmStr] = (opts.timeHHMM || "07:30").split(":");
  const hNum = Math.max(0, Math.min(23, Number(hhStr) || 0));
  const mNum = Math.max(0, Math.min(59, Number(mmStr) || 0));
  if (opts.mode === "daily") {
    return `${mNum} ${hNum} * * *`;
  }
  if (opts.mode === "weekly") {
    const validDays = opts.weekdays.length > 0 ? opts.weekdays : [1];
    // 按周一到周日排序输出
    const order = [1, 2, 3, 4, 5, 6, 0];
    const sorted = order.filter((d) => validDays.includes(d));
    return `${mNum} ${hNum} * * ${sorted.join(",")}`;
  }
  return (opts.rawCron || "").trim().replace(/\s+/g, " ");
}

export function formatCronHuman(cron: string): string {
  const clean = (cron || "").trim().replace(/\s+/g, " ");
  if (!clean) return "未设置";
  const parts = clean.split(" ");
  if (parts.length !== 5) return clean;
  const [min, hour, dom, mon, dow] = parts;

  if (min === "0" && /^\*\/(\d+)$/.test(hour) && dom === "*" && mon === "*" && dow === "*") {
    return `每 ${hour.slice(2)} 小时`;
  }
  if (min === "0" && hour === "*" && dom === "*" && mon === "*" && dow === "*") {
    return "每 1 小时";
  }
  if (/^\d{1,2}$/.test(min) && /^\d{1,2}$/.test(hour) && dom === "*" && mon === "*") {
    const hhmm = `${pad2(Number(hour))}:${pad2(Number(min))}`;
    if (dow === "*") return `每天 ${hhmm}`;
    const days = parseWeekdayList(dow);
    if (days && days.length > 0) {
      const names = days.map((d) => WEEKDAY_NAME_MAP[String(d)] || String(d));
      return `每周${names.join("、")} ${hhmm}`;
    }
  }
  return clean;
}
