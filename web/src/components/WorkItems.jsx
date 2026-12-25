import { Link } from 'react-router-dom';

import { dueLabel } from '../utils/commitmentDates';

export default function WorkItems({ items }) {
  return <div className="space-y-3">{items.map((item) => <article key={item.id} className="card border border-stone-200">
    <Link className="font-semibold text-teal-800 hover:underline" to={`/work/${item.id}`}>{item.title}</Link>
    <p className="text-sm text-stone-500 mt-1">{dueLabel(item)}{item.fulfillment_pending ? ' · Delivery or submission still needed' : ''}</p>
    {!!item.blockers?.length && <p className="text-sm text-amber-700 mt-1">{item.blockers.join(' · ')}</p>}
    {item.reminder_message && item.reminder_state && item.reminder_state !== 'none' &&
      <p role="status" className={`text-sm mt-1 ${['awaiting_phone_sync', 'missed'].includes(item.reminder_state) ? 'text-amber-800' : 'text-stone-500'}`}>{item.reminder_message}</p>}
    <Link className="inline-block text-sm text-teal-800 hover:underline mt-2" to={`/work/${item.id}`}>Start or record progress</Link>
  </article>)}</div>;
}
