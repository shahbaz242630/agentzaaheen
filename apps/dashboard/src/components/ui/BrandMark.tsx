// Agent Zaaheen's mark: the Zaaheen Z on a green round, the same drawing as public/favicon.svg. Its colours are the
// brand's own, so they stay the same in light and dark. Decorative: the name always sits beside it.
export function BrandMark({ className = "size-7" }: { className?: string }) {
  return (
    <svg viewBox="6 6 52 52" aria-hidden="true" className={`shrink-0 ${className}`}>
      <circle cx="32" cy="32" r="26" fill="#faf8f3" />
      <circle cx="32" cy="32" r="24.4" fill="#7fae8e" />
      <path
        d="M22 23h20L22 41h20"
        fill="none"
        stroke="#26221c"
        strokeWidth="5.4"
        strokeLinejoin="round"
        strokeLinecap="round"
      />
    </svg>
  );
}
