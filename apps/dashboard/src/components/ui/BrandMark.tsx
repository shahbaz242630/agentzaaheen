// Agent Zaaheen's mark: a watchful eye on a rounded square. Decorative: the name always sits beside it.
export function BrandMark({ className = "size-7" }: { className?: string }) {
  return (
    <svg viewBox="0 0 28 28" aria-hidden="true" className={`shrink-0 ${className}`}>
      <rect x=".5" y=".5" width="27" height="27" rx="7" className="fill-mark stroke-line-strong" />
      <path
        d="M5 14c2.6-4.2 5.6-6.2 9-6.2s6.4 2 9 6.2c-2.6 4.2-5.6 6.2-9 6.2S7.6 18.2 5 14z"
        className="fill-none stroke-brand"
        strokeWidth="1.6"
      />
      <circle cx="14" cy="14" r="2.6" className="fill-brand" />
    </svg>
  );
}
