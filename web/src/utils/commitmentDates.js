export function dueLabel(item) {
  const date = item.due_date || item.data?.due_date;
  if (date) return `Due ${new Date(`${date}T12:00:00`).toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric', year: 'numeric' })} · time not stated`;
  return item.due_at ? `Due ${new Date(`${item.due_at}${/(?:[zZ]|[+-]\d{2}:\d{2})$/.test(item.due_at) ? '' : 'Z'}`).toLocaleString()}` : 'No deadline recorded';
}

