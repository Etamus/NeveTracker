import { StyledSelect } from "./StyledSelect";

const timeOptions = (count: number) => Array.from({ length: count }, (_, n) => {
  const value = String(n).padStart(2, "0");
  return { value, label: value };
});
const hours = timeOptions(24);
const minutes = timeOptions(60);

export default function ScheduleTimeSelect({ label, value, minimum = "00:00", disabled = false, onChange }: {
  label: string; value: string; minimum?: string; disabled?: boolean; onChange: (time: string) => void;
}) {
  const [hour, minute] = value.split(":");
  const [minHour, minMinute] = minimum.split(":");
  return <div className="schedule-field" role="group" aria-label={label}>
    <span>{label}</span>
    <div className="schedule-clock">
      <StyledSelect ariaLabel={`${label} — horas`} value={hour} disabled={disabled}
        options={hours.filter(option => option.value >= minHour)}
        onChange={next => onChange(`${next}:${next === minHour && minute < minMinute ? minMinute : minute}`)} />
      <span aria-hidden="true">:</span>
      <StyledSelect ariaLabel={`${label} — minutos`} value={minute} disabled={disabled}
        options={hour === minHour ? minutes.filter(option => option.value >= minMinute) : minutes}
        onChange={next => onChange(`${hour}:${next}`)} />
    </div>
  </div>;
}
