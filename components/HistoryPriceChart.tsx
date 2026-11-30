import { CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

export type HistoryPoint = { date: string; minimum: number | null; average: number | null; maximum: number | null; offers: number };

export default function HistoryPriceChart({ series, money }: { series: HistoryPoint[]; money: Intl.NumberFormat }) {
  const dateLabel = (value: string) => value.split("-").reverse().join("/");
  return <ResponsiveContainer width="100%" height={280} minWidth={0} debounce={60}>
    <LineChart data={series} margin={{ top: 8, right: 12, left: 0, bottom: 8 }}>
      <CartesianGrid stroke="var(--border)" strokeDasharray="3 3" />
      <XAxis minTickGap={32} dataKey="date" tickFormatter={dateLabel} tick={{ fill: "var(--muted)", fontSize: 10 }} />
      <YAxis width={52} tick={{ fill: "var(--muted)", fontSize: 10 }} />
      <Tooltip labelFormatter={(label) => dateLabel(String(label))} formatter={(value) => money.format(Number(value))} itemStyle={{ fontSize: 13, fontWeight: 500 }} contentStyle={{ fontFamily: "inherit", fontSize: 13, lineHeight: 1.4, background: "var(--surface)", borderColor: "var(--border)", borderRadius: 8 }} />
      <Legend wrapperStyle={{ fontFamily: "inherit", fontSize: 13, fontWeight: 500, lineHeight: 1.4 }} />
      <Line dataKey="minimum" name="Mínimo" stroke="var(--success)" dot={false} />
      <Line dataKey="average" name="Média" stroke="var(--accent)" strokeWidth={2} dot={false} />
      <Line dataKey="maximum" name="Máximo" stroke="var(--muted)" dot={false} />
    </LineChart>
  </ResponsiveContainer>;
}
