import { useId } from "react";

/**
 * SchemaSentinel mark: a shield (the sentinel) holding three schema rows, the last one shorter and watched by a glowing point.
 * Uses useId so several logos on one page never share gradient ids.
 */
export function LogoMark({ size = 30, className = "" }: { size?: number; className?: string }) {
  const id = useId().replace(/:/g, "");
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" fill="none" className={className} aria-hidden="true">
      <defs>
        <linearGradient id={`${id}-f`} x1="6" y1="3" x2="27" y2="29" gradientUnits="userSpaceOnUse">
          <stop stopColor="#9ad8ff" />
          <stop offset="0.55" stopColor="#5aa9e6" />
          <stop offset="1" stopColor="#8f7bf0" />
        </linearGradient>
        <linearGradient id={`${id}-h`} x1="16" y1="3" x2="16" y2="16" gradientUnits="userSpaceOnUse">
          <stop stopColor="#fff" stopOpacity="0.45" />
          <stop offset="1" stopColor="#fff" stopOpacity="0" />
        </linearGradient>
        <radialGradient id={`${id}-g`} cx="0" cy="0" r="1" gradientUnits="userSpaceOnUse" gradientTransform="translate(21.2 20.4) scale(4)">
          <stop stopColor="#d9fff0" />
          <stop offset="0.45" stopColor="#4cc38a" />
          <stop offset="1" stopColor="#4cc38a" stopOpacity="0" />
        </radialGradient>
      </defs>
      <path d="M16 2.2 27.4 6.3c.6.2 1 .8 1 1.4v6.9c0 7.1-4.9 12.6-11.7 15.1a2 2 0 0 1-1.4 0C8.5 27.2 3.6 21.7 3.6 14.6V7.7c0-.6.4-1.2 1-1.4L16 2.2Z" fill={`url(#${id}-f)`} />
      <path d="M16 2.2 27.4 6.3c.6.2 1 .8 1 1.4v6.9c0 1.2-.1 2.3-.4 3.4H4c-.3-1.1-.4-2.2-.4-3.4V7.7c0-.6.4-1.2 1-1.4L16 2.2Z" fill={`url(#${id}-h)`} />
      <rect x="9.4" y="9.6" width="13.2" height="2.9" rx="1.45" fill="#07111c" fillOpacity="0.9" />
      <rect x="9.4" y="14.6" width="13.2" height="2.9" rx="1.45" fill="#07111c" fillOpacity="0.9" />
      <rect x="9.4" y="19.6" width="8.4" height="2.9" rx="1.45" fill="#07111c" fillOpacity="0.9" />
      <circle cx="21.2" cy="21.05" r="4" fill={`url(#${id}-g)`} />
      <circle cx="21.2" cy="21.05" r="1.75" fill="#eafff5" />
    </svg>
  );
}

export function Wordmark({ className = "" }: { className?: string }) {
  return (
    <span className={`whitespace-nowrap text-[16px] leading-none tracking-[-0.025em] ${className}`}>
      <span className="font-semibold text-[#f2f5f9]">Schema</span>
      <span className="font-normal text-[#9fb0c3]">Sentinel</span>
    </span>
  );
}
