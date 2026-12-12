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
          <stop offset="0%" stopColor="#1C2130" />
          <stop offset="100%" stopColor="#090B10" />
        </linearGradient>
      </defs>
      <rect
        x="2"
        y="2"
        width="16"
        height="16"
        rx="3.5"
        stroke="rgba(226, 232, 240, 0.24)"
        strokeWidth="1.4"
        fill="url(#aether-brand-metal)"
      />
      <path
        d="M6.25 14L10 5.5L13.75 14"
        stroke="#F1F5F9"
        strokeWidth="1.65"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <circle cx="10" cy="11.5" r="1.55" fill="#818CF8" />
    </svg>
  );
}
