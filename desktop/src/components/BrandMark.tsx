export function BrandMark() {
  return (
    <svg
      width="22"
      height="22"
      viewBox="0 0 20 20"
      fill="none"
      aria-hidden="true"
    >
      <defs>
        <linearGradient id="aether-brand-metal" x1="0" y1="0" x2="20" y2="20" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#343746" />
          <stop offset="100%" stopColor="#1E1F29" />
        </linearGradient>
      </defs>
      <rect
        x="2"
        y="2"
        width="16"
        height="16"
        rx="3.5"
        stroke="#44475A"
        strokeWidth="1.4"
        fill="url(#aether-brand-metal)"
      />
      <path
        d="M6.25 14L10 5.5L13.75 14"
        stroke="#F8F8F2"
        strokeWidth="1.65"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <circle cx="10" cy="11.5" r="1.55" fill="#BD93F9" />
    </svg>
  );
}
