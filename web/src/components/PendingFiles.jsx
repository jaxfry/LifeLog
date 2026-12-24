import { X } from 'lucide-react';

export default function PendingFiles({ files, onChange, pending }) {
  if (!files.length) return null;
  return <div className="space-y-2 text-left text-sm">
    <p role="status" className="text-stone-600">{pending ? 'Uploading…' : 'Ready to save. Check privacy before uploading.'}</p>
    <ul className="divide-y divide-stone-200">
      {files.map((file, index) => <li key={index} className="flex items-center justify-between gap-2">
        <span className="break-all">{file.name}</span>
        <button type="button" className="quiet-button shrink-0" disabled={pending}
          aria-label={`Remove ${file.name}`} onClick={() => onChange(files.filter((_, i) => i !== index))}>
          <X size={16} />
        </button>
      </li>)}
    </ul>
  </div>;
}
