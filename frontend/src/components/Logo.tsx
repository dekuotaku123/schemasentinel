/** SchemaSentinel mark: an orange push-pin, the "pin board" the workspace is built around. */
export function LogoMark({ size = 30, className = "" }: { size?: number; className?: string }) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" fill="none" className={className} aria-hidden="true">
      <g transform="rotate(38 16 16)">
        <path d="M16 19.5v10" stroke="#6b6258" strokeWidth="1.8" strokeLinecap="round" />
        <path d="M10.2 18.6c0-1.6 1.4-2.9 2.6-3.3l.6-7.2h5.2l.6 7.2c1.2.4 2.6 1.7 2.6 3.3H10.2Z" fill="#e0592a" />
        <path d="M11.3 4.4c0-.9.7-1.6 1.6-1.6h6.2c.9 0 1.6.7 1.6 1.6v.6c0 .9-.7 1.6-1.6 1.6h-6.2c-.9 0-1.6-.7-1.6-1.6v-.6Z" fill="#e0592a" />
        <path d="M13.4 6.6h5.2v1.6h-5.2z" fill="#b8431a" />
        <path d="M12.6 9.2h1.6l-.4 6.2h-1.4z" fill="#fff" fillOpacity="0.35" />
        <path d="M10.2 18.6h11.6c0 .3 0 .6-.1.9H10.3c-.1-.3-.1-.6-.1-.9Z" fill="#b8431a" />
      </g>
    </svg>
  );
}

export function Wordmark({ className = "" }: { className?: string }) {
  return <span className={`display whitespace-nowrap text-[18px] leading-none tracking-[0.01em] text-ink ${className}`}>Schema Sentinel</span>;
}
