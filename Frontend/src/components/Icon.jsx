// Small line icons (24x24 grid, drawn with currentColor) so the app needs no icon package.
const PATHS = {
  home: "M3 11 12 4l9 7M5 10v10h5v-6h4v6h5V10",
  flow: "M3 6h5v5H3zM16 6h5v5h-5zM9.5 18h5v-5h-5zM8 8.5h8M18.5 11v2.5a2 2 0 0 1-2 2H14.5M5.5 11v2.5a2 2 0 0 0 2 2h2",
  folder: "M3 6.5A1.5 1.5 0 0 1 4.5 5H9l2 2.5h8.5A1.5 1.5 0 0 1 21 9v9.5a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 18.5z",
  bot: "M7 8h10a3 3 0 0 1 3 3v6a3 3 0 0 1-3 3H7a3 3 0 0 1-3-3v-6a3 3 0 0 1 3-3zM12 4v4M9 13.5h.01M15 13.5h.01M9.5 17h5",
  user: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4.5 20a7.5 7.5 0 0 1 15 0",
  log: "M6 3.5h9l4 4V20.5H6zM14.5 3.5v4.5H19M9 12h7M9 15.5h7M9 8.5h2.5",
  pulse: "M3 12h4l2.5-6 4 12 2.5-6h5",
  split: "M3 12h6m0 0c4 0 4-6 8-6h4M9 12c4 0 4 6 8 6h4M18 3.5 20.5 6 18 8.5M18 15.5l2.5 2.5-2.5 2.5",
  chart: "M4 4v16h16M8 16v-4M12 16V8M16 16v-6",
  tune: "M4 7h9m4 0h3M4 17h3m4 0h9M15 4.5v5M9 14.5v5",
  arrow: "M4 12h15M14 6l6 6-6 6",
  warn: "M12 4 2.8 19.5h18.4zM12 10v4.5M12 17h.01",
  retry: "M4 12a8 8 0 0 1 13.7-5.6L20 9M20 4v5h-5M20 12a8 8 0 0 1-13.7 5.6L4 15M4 20v-5h5",
  play: "M7 5v14l11-7z",
  stop: "M7 7h10v10H7z",
  minus: "M5 12h14",
  plus: "M12 5v14M5 12h14",
  close: "M6 6l12 12M18 6 6 18",
  gear: "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM19.4 13.5l1.6 1.2-2 3.4-1.9-.7a7 7 0 0 1-1.6.9L15.2 20h-4l-.3-1.7a7 7 0 0 1-1.6-.9l-1.9.7-2-3.4 1.6-1.2a7 7 0 0 1 0-1.9L5.4 10.4l2-3.4 1.9.7a7 7 0 0 1 1.6-.9L11.2 5h4l.3 1.8a7 7 0 0 1 1.6.9l1.9-.7 2 3.4-1.6 1.2a7 7 0 0 1 0 1.9z",
};

export default function Icon({ name, size = 18, className = "" }) {
  return (
    <svg className={`icon ${className}`} width={size} height={size} viewBox="0 0 24 24" fill="none"
         stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={PATHS[name]} />
    </svg>
  );
}
