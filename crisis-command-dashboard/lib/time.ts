// The API returns ISO-8601 UTC timestamps ("2026-12-04T10:00:00Z"). Older rows may lack the Z;
// treat those as UTC too, then render in the viewer's local time zone.
export function parseApiTime(value?: string | null): Date | null {
  if (!value) return null
  let v = value.trim().replace(" ", "T")
  if (!/[zZ]|[+-]\d\d:?\d\d$/.test(v)) v += "Z"
  const d = new Date(v)
  return isNaN(d.getTime()) ? null : d
}

export function formatLocalTime(value?: string | null) {
  const d = parseApiTime(value)
  return d ? d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" }) : ""
}

export function formatLocalDateTime(value?: string | null) {
  const d = parseApiTime(value)
  return d ? d.toLocaleString(undefined, { dateStyle: "short", timeStyle: "short" }) : ""
}
