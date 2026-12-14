/**
 * Authored icon set — 24px grid, 1.5px stroke, round caps, no fills.
 *
 * Deliberately not an icon font and deliberately not emoji. This dashboard runs
 * on a loopback network next to a device that may have no internet at all; a
 * webfont that fails to load would take every status glyph with it, and the
 * design brief requires that every state show an icon AND a word AND a colour.
 */

import type { ReactNode } from 'react';

export type IconName =
  | 'alert-triangle'
  | 'blur'
  | 'check-circle'
  | 'chevron-down'
  | 'crosshair'
  | 'eraser'
  | 'history'
  | 'info'
  | 'link-off'
  | 'mic'
  | 'pause-circle'
  | 'phone'
  | 'play-circle'
  | 'route'
  | 'shield'
  | 'shield-alert'
  | 'square'
  | 'user'
  | 'user-search'
  | 'video-off'
  | 'x';

const PATHS: Record<IconName, ReactNode> = {
  'alert-triangle': (
    <>
      <path d="M10.3 3.9 1.8 18.1A2 2 0 0 0 3.5 21h17a2 2 0 0 0 1.7-2.9L13.7 3.9a2 2 0 0 0-3.4 0Z" />
      <path d="M12 9v4" />
      <path d="M12 17h.01" />
    </>
  ),
  blur: (
    <>
      <path d="M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18Z" />
      <path d="M12 3v18" />
      <path d="M8.5 6.2h.01M8.5 10h.01M8.5 13.8h.01M8.5 17.6h.01" />
      <path d="M5.2 8.4h.01M5.2 12h.01M5.2 15.6h.01" />
    </>
  ),
  'check-circle': (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="m8.5 12.2 2.4 2.4 4.6-4.9" />
    </>
  ),
  'chevron-down': <path d="m6 9.5 6 6 6-6" />,
  crosshair: (
    <>
      <path d="M12 2v6M12 16v6M2 12h6M16 12h6" />
      <circle cx="12" cy="12" r="3" />
    </>
  ),
  eraser: (
    <>
      <path d="M18.5 12.5 12 19H7.5L4 15.5a1.5 1.5 0 0 1 0-2.1l8-8a1.5 1.5 0 0 1 2.1 0l4.4 4.4a1.5 1.5 0 0 1 0 2.1Z" />
      <path d="M8.5 8.5 15 15" />
      <path d="M12 21h8" />
    </>
  ),
  history: (
    <>
      <path d="M3 12a9 9 0 1 0 2.6-6.4" />
      <path d="M3 4.5V9h4.5" />
      <path d="M12 7.5V12l3 1.8" />
    </>
  ),
  info: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 11v5" />
      <path d="M12 8h.01" />
    </>
  ),
  'link-off': (
    <>
      <path d="M9.5 14.5 7 17a3.5 3.5 0 0 1-5-5l2.5-2.5" />
      <path d="M14.5 9.5 17 7a3.5 3.5 0 0 1 5 5l-2.5 2.5" />
      <path d="m3 3 18 18" />
    </>
  ),
  mic: (
    <>
      <rect x="9" y="2.5" width="6" height="11" rx="3" />
      <path d="M5.5 11a6.5 6.5 0 0 0 13 0" />
      <path d="M12 17.5V21" />
    </>
  ),
  'pause-circle': (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M10 9.5v5M14 9.5v5" />
    </>
  ),
  phone: (
    <path d="M6.2 3.5h3l1.5 3.8-1.9 1.2a11 11 0 0 0 5.7 5.7l1.2-1.9 3.8 1.5v3a1.7 1.7 0 0 1-1.9 1.7A15.5 15.5 0 0 1 4.5 5.4a1.7 1.7 0 0 1 1.7-1.9Z" />
  ),
  'play-circle': (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="m10.3 9 5 3-5 3V9Z" />
    </>
  ),
  route: (
    <>
      <circle cx="6" cy="18" r="2.5" />
      <circle cx="18" cy="6" r="2.5" />
      <path d="M8.5 18h5a3.5 3.5 0 0 0 0-7h-3a3.5 3.5 0 0 1 0-7h5" />
    </>
  ),
  shield: (
    <path d="M12 3 5 5.7v5.1c0 4.2 2.8 8.1 7 10.2 4.2-2.1 7-6 7-10.2V5.7L12 3Z" />
  ),
  'shield-alert': (
    <>
      <path d="M12 3 5 5.7v5.1c0 4.2 2.8 8.1 7 10.2 4.2-2.1 7-6 7-10.2V5.7L12 3Z" />
      <path d="M12 8.5v4" />
      <path d="M12 16h.01" />
    </>
  ),
  square: <rect x="4.5" y="4.5" width="15" height="15" rx="2" />,
  user: (
    <>
      <circle cx="12" cy="8.5" r="3.5" />
      <path d="M5 20a7 7 0 0 1 14 0" />
    </>
  ),
  'user-search': (
    <>
      <circle cx="10" cy="8" r="3.5" />
      <path d="M4 19.5a6 6 0 0 1 8.2-5.6" />
      <circle cx="17" cy="17" r="3" />
      <path d="m19.3 19.3 2.2 2.2" />
    </>
  ),
  'video-off': (
    <>
      <path d="M13.5 6.5h-8a2 2 0 0 0-2 2v7a2 2 0 0 0 2 2h9a2 2 0 0 0 2-2v-3" />
      <path d="m16.5 10 4-2.5v9l-4-2.5" />
      <path d="m3 3 18 18" />
    </>
  ),
  x: <path d="m6 6 12 12M18 6 6 18" />,
};

interface IconProps {
  name: IconName;
  size?: number;
  className?: string;
}

export function Icon({ name, size = 16, className }: IconProps) {
  return (
    <svg
      className={className}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      {PATHS[name]}
    </svg>
  );
}
