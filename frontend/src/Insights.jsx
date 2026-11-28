// At-a-glance view of the plan: what is due next, how heavy each week is,
// and how much of each course's grade is still ahead.

const DAY = 86400000;
const parse = (iso) => new Date(iso + "T00:00:00");
const daysBetween = (a, b) => Math.round((parse(b) - parse(a)) / DAY);

// Monday of the week a date falls in
const weekOf = (iso) => {
  const d = parse(iso);
  d.setDate(d.getDate() - ((d.getDay() + 6) % 7));
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
};

const fmt = (iso) => parse(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short" });

function countdown(n) {
  if (n < 0) return `${-n}d ago`;
  if (n === 0) return "today";
  if (n === 1) return "tomorrow";
  return `in ${n} days`;
}

export default function Insights({ items, tasks, done, taskKey, today, colorFor }) {
  const upcoming = items
    .filter((it) => it.due_date && it.due_date >= today)
    .sort((a, b) => a.due_date.localeCompare(b.due_date) || b.grade_weight - a.grade_weight)
    .slice(0, 5);

  // Hours per week, split into done and still to do
  const weeks = {};
  tasks.forEach((t) => {
    const w = (weeks[weekOf(t.day)] ||= { total: 0, done: 0 });
    w.total += t.hours;
    if (done[taskKey(t)]) w.done += t.hours;
  });
  const weekRows = Object.entries(weeks).sort(([a], [b]) => a.localeCompare(b));
  const maxWeek = Math.max(1, ...weekRows.map(([, w]) => w.total));
  const busiest = weekRows.reduce((best, row) => (row[1].total > (best?.[1].total || 0) ? row : best), null);

  // Grade weight per course, and how much of it is still ahead of today
  const courses = {};
  items.forEach((it) => {
    const c = (courses[it.course] ||= { total: 0, ahead: 0 });
    c.total += Number(it.grade_weight) || 0;
    if (!it.due_date || it.due_date >= today) c.ahead += Number(it.grade_weight) || 0;
  });

  const hoursTotal = tasks.reduce((a, t) => a + t.hours, 0);
  const hoursDone = tasks.reduce((a, t) => a + (done[taskKey(t)] ? t.hours : 0), 0);

  return (
    <section className="grid gap-6 lg:grid-cols-2" aria-label="Plan overview">
      <div className="sheet p-5">
        <h2 className="font-display text-xl font-bold">Coming up</h2>
        {upcoming.length === 0 ? (
          <p className="mt-2 text-sm text-ink-soft">No deadlines ahead of today.</p>
        ) : (
          <ul className="mt-3 divide-y divide-rule">
            {upcoming.map((it, i) => {
              const n = daysBetween(today, it.due_date);
              const urgent = n <= 3;
              return (
                <li key={i} className="flex items-baseline gap-3 py-2">
                  <span
                    className={`w-20 shrink-0 text-sm font-semibold tabular-nums ${urgent ? "text-pen" : ""}`}
                  >
                    {countdown(n)}
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="swipe text-sm font-medium" style={{ "--c": colorFor(it.course) }}>
                      {it.course}
                    </span>{" "}
                    <span className="text-sm">{it.title}</span>
                    <span className="block text-xs text-ink-soft">
                      {fmt(it.due_date)}
                      {it.grade_weight > 0 && `, ${it.grade_weight}% of grade`}
                    </span>
                  </span>
                </li>
              );
            })}
          </ul>
        )}
      </div>

      <div className="sheet p-5">
        <div className="flex items-baseline justify-between gap-3">
          <h2 className="font-display text-xl font-bold">Weekly load</h2>
          <span className="text-sm tabular-nums text-ink-soft">
            {Math.round(hoursDone * 10) / 10} of {Math.round(hoursTotal * 10) / 10}h done
          </span>
        </div>
        <ul className="mt-3 space-y-1.5">
          {weekRows.map(([wk, w]) => (
            <li key={wk} className="grid grid-cols-[4.5rem_1fr_3rem] items-center gap-2 text-sm">
              <span className="text-ink-soft">{fmt(wk)}</span>
              <span
                className="relative h-3 overflow-hidden rounded-sm bg-paper"
                role="img"
                aria-label={`Week of ${fmt(wk)}: ${w.total} hours planned, ${w.done} done`}
              >
                <span
                  className="absolute inset-y-0 left-0 bg-rule"
                  style={{ width: `${(w.total / maxWeek) * 100}%` }}
                />
                <span
                  className="absolute inset-y-0 left-0 bg-ink"
                  style={{ width: `${(w.done / maxWeek) * 100}%` }}
                />
              </span>
              <span className="text-right tabular-nums">{Math.round(w.total * 10) / 10}h</span>
            </li>
          ))}
        </ul>
        {busiest && (
          <p className="mt-3 text-xs text-ink-soft">
            Heaviest week starts {fmt(busiest[0])}. Getting ahead the week before makes it lighter.
          </p>
        )}
      </div>

      <div className="sheet p-5 lg:col-span-2">
        <h2 className="font-display text-xl font-bold">Grade still in play</h2>
        <p className="text-sm text-ink-soft">
          Share of each course's grade that is still ahead of you, from the weights in the syllabus.
        </p>
        <ul className="mt-3 grid gap-3 sm:grid-cols-2">
          {Object.entries(courses).map(([c, v]) => {
            const pct = v.total ? Math.round((v.ahead / v.total) * 100) : 0;
            return (
              <li key={c} className="space-y-1">
                <div className="flex justify-between gap-2 text-sm">
                  <span className="swipe font-medium" style={{ "--c": colorFor(c) }}>
                    {c}
                  </span>
                  <span className="tabular-nums text-ink-soft">
                    {Math.round(v.ahead)}% of {Math.round(v.total)}%
                  </span>
                </div>
                <div className="h-2 overflow-hidden rounded-full bg-paper">
                  <div className="h-full" style={{ width: `${pct}%`, background: colorFor(c) }} />
                </div>
              </li>
            );
          })}
        </ul>
      </div>
    </section>
  );
}
