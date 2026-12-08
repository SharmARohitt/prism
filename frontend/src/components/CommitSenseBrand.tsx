import { useId } from "react";

type CommitSenseBrandProps = {
  size?: "compact" | "small" | "medium";
  className?: string;
  showWordmark?: boolean;
};

const sizeClasses = {
  compact: { icon: "h-4 w-4 -mr-0.75", text: "text-[10px]", gap: "gap-0" },
  small: { icon: "h-6 w-6 -mr-1", text: "text-sm", gap: "gap-0" },
  medium: { icon: "h-8 w-8 -mr-1.25", text: "text-base", gap: "gap-0" },
};

export function CommitSenseBrand({
  size = "medium",
  className = "",
  showWordmark = true,
}: CommitSenseBrandProps) {
  const gradientId = `commitsense-gradient-${useId().replace(/:/g, "")}`;
  const dimensions = sizeClasses[size];

  return (
    <span
      role="img"
      aria-label="CommitSense"
      className={`inline-flex shrink-0 items-center ${dimensions.gap} ${className}`}
    >
      <svg
        aria-hidden="true"
        viewBox="0 0 48 48"
        className={`${dimensions.icon} shrink-0`}
        fill="none"
        xmlns="http://www.w3.org/2000/svg"
      >
        <defs>
          <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="48" gradientUnits="userSpaceOnUse">
            <stop stopColor="#ED1B24" />
            <stop offset=".26" stopColor="#ED1B24" />
            <stop offset=".56" stopColor="#ED1B24" />
            <stop offset=".84" stopColor="#ED1B24" />
            <stop offset="1" stopColor="#ED1B24" />
          </linearGradient>
        </defs>
        <circle cx="24" cy="24" r="14" fill="#070C2B" />
        <path
          d="M37.5 12A18 18 0 1 0 37.5 36"
          stroke={`url(#${gradientId})`}
          strokeWidth="8.5"
          strokeLinecap="round"
        />
        <path
          d="M24 19.2v9.6m2.6 1.2 6.9-5.3"
          stroke="#F8FAFC"
          strokeWidth="2.5"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
        <circle cx="24" cy="16" r="3.1" fill="#070C2B" stroke="#F8FAFC" strokeWidth="2.5" />
        <circle cx="24" cy="32" r="3.1" fill="#070C2B" stroke="#F8FAFC" strokeWidth="2.5" />
        <circle cx="35.8" cy="23.6" r="3.1" fill="#070C2B" stroke="#F8FAFC" strokeWidth="2.5" />
      </svg>
      {showWordmark && (
        <span className={`whitespace-nowrap font-semibold leading-none tracking-[-0.035em] text-[var(--text-primary)] ${dimensions.text}`}>
          ommitSense
        </span>
      )}
    </span>
  );
}
