---
name: Clinical Precision Matrix
surface: ui_dashboard (caregiver monitoring instrument)
mode: operate
colors:
  background: '#0D131C'
  surface-container-lowest: '#070E1A'
  surface-container-low: '#141C28'
  surface-container: '#18202C'
  surface-container-high: '#222A37'
  surface-container-highest: '#2D3542'
  outline-hairline: '#212C3C'
  outline-strong: '#3A4759'
  outline: '#889295'
  outline-variant: '#3F484A'
  on-surface: '#DBE3F4'
  on-surface-variant: '#BEC8CA'
  primary: '#87D2E0'
  primary-fixed: '#A3EEFD'
  primary-container: '#2A7B88'
  on-primary: '#00363E'
  on-primary-fixed: '#001F24'
  tertiary: '#3CE36A'
  tertiary-container: '#008334'
  on-tertiary-fixed: '#002108'
  secondary-fixed-dim: '#FFBA38'
  on-secondary-fixed: '#281900'
  secondary-surface: '#2A1E00'
  error: '#FFB4AB'
  error-container: '#93000A'
  on-error-container: '#FFDAD6'
  error-surface: '#2A0E0C'
  on-ok-strong: '#E0FFDD'
  on-alarm-container: '#FFDAD6'
  warn-text-soft: '#E8D3A8'
  letterbox: '#05080D'
typography:
  headline-lg: { fontFamily: Inter, fontSize: 30px, fontWeight: '600', lineHeight: 36px, letterSpacing: -0.02em }
  headline-md: { fontFamily: Inter, fontSize: 20px, fontWeight: '600', lineHeight: 28px }
  headline-sm: { fontFamily: Inter, fontSize: 14px, fontWeight: '600', lineHeight: 20px, letterSpacing: 0.04em }
  body-lg: { fontFamily: Inter, fontSize: 15px, fontWeight: '400', lineHeight: 24px }
  body-md: { fontFamily: Inter, fontSize: 13px, fontWeight: '400', lineHeight: 20px }
  body-sm: { fontFamily: Inter, fontSize: 12px, fontWeight: '400', lineHeight: 18px }
  label-caps: { fontFamily: Inter, fontSize: 10px, fontWeight: '600', lineHeight: 12px, letterSpacing: 0.1em }
  data-xl: { fontFamily: JetBrains Mono, fontSize: 40px, fontWeight: '500', lineHeight: 40px }
  data-lg: { fontFamily: JetBrains Mono, fontSize: 24px, fontWeight: '500', lineHeight: 28px }
  data-md: { fontFamily: JetBrains Mono, fontSize: 17px, fontWeight: '500', lineHeight: 24px }
  data-sm: { fontFamily: JetBrains Mono, fontSize: 12px, fontWeight: '400', lineHeight: 18px }
radius:
  chip: 4px
  control: 8px
  card: 10px
spacing:
  base: 8px
  gutter: 24px
  margin: 24px
  card-padding: 16px
---

## What this surface is

A sighted caregiver's monitoring instrument for a blind person moving around their own
home. The blind user never looks at it — they are guided by spatial audio. Context is
indoor: floor-plan routing between rooms and household hazards, not street navigation.

It is a **medical monitoring instrument**, not a consumer app and not a sci-fi console.
The emotional target is confidence, focus, and calm under pressure. The caregiver should be
able to read the top of the screen from three metres away and know whether to get up.

## Colors

Deep near-black slate to survive a dim room at 3 a.m. **One accent only** — a desaturated
teal-blue — for active states, primary actions and current selection. Never decoration.

- **Green `#3CE36A`** — nominal, live, safe.
- **Amber `#FFBA38`** — governance intervention, cautionary trend, attention required.
- **Red `#FFB4AB` on `#93000A`** — immediate hazard, critical alarm, SOS.

Amber and red appear only for genuine governance, hazard and SOS states. Every status
carries an icon **and** a word **and** a colour — never colour alone (the caregiver may be
colour-blind, and the whole product exists because vision is not assumed).

## Typography

Two functional roles, no third.

1. **Inter** — prose, labels, navigation, buttons. Human-readable layer.
2. **JetBrains Mono, `tabular-nums`** — every numeric readout and every timestamp in the
   reasoning trail. Fluctuating numbers must not jitter the layout, and columns of figures
   must align for rapid comparison.

Both are loaded from Google Fonts with real system fallbacks (`system-ui` /
`ui-monospace`); the device may be offline, and the layout must not shift when it is.

Inter is a pinned choice, not a default. `BLIND_Dashboard_Stitch_Prompt.md` names
it, and a medical instrument is the one context where an unremarkable face is the
point: nothing about the lettering should compete with the reading. The design
detector flags Inter as overused; that flag is acknowledged and overridden by the
brief.

## Layout

8px grid. 24px gutters, 24px margins. Fixed grid on desktop so instrument readouts stay in
predictable positions.

Vertical order is deliberate and is a product decision, not a visual one:

1. **Header, 56px** — wordmark, link state, voice query, caregiver controls.
2. **Honesty bar, 44px** — persistent, never dismissible, above all telemetry.
3. **Critical alert region** — appears only for governance and ADL alerts; `aria-live="assertive"`.
4. **Status spine, ~104px** — the loudest element on the page. One sentence of state.
5. **Body grid** — `320px | 1fr | 380px`, collapsing to two columns under 1280px and one
   under 900px.

## Elevation

No shadows, no blur, no gradients, no glow, no scanlines. Hierarchy is **tonal layering plus
hairline outlines**.

- Level 0 (canvas) `#0D131C`
- Level 1 (cards) `#141C28`, 1px `#212C3C`, 10px radius
- Level 2 (dialogs, takeovers) same fill, 1px `#3A4759`

State changes are colour fills and border shifts. Nothing lifts.

`letterbox` (`#05080D`) is the one surface below level 0. It sits behind the
video frame so the bars around a portrait feed read as *absence of image* rather
than as another panel.

## Components

- **Card** — 1px hairline, 10px radius, a header strip on `#222A37` at 50% carrying the
  title in `headline-sm` uppercase and, where relevant, a **provenance chip**.
- **Provenance chip** — the honesty mechanism made visual. `LIVE` (green) means the numbers
  come from the running pipeline this second. `DEMO SEQUENCE` (amber, outlined) means the
  panel is driven by a scripted sequence. A caregiver must never have to guess which.
- **Buttons** — 8px radius, 32px high. Primary: teal container fill, teal-fixed text,
  1px teal border. Secondary: transparent, 1px outline. Destructive: red container.
  Every one ships default, hover, focus-visible, active, disabled and busy.
- **Meter** — 3px bar on a ruled track. The rule marks are a measuring scale, not texture.
- **Readout** — `data-md` mono over a `label-caps` label. Unknown values render `—`, never
  a plausible-looking placeholder.
- **Icons** — authored inline SVG on a 24px grid at 1.5px stroke. No icon font, no emoji.
  The dashboard has to work with the network down.

## Motion

150–220ms, `cubic-bezier(0.22, 1, 0.36, 1)`. Motion conveys state only. The single authored
moment is the status spine changing severity — it is the one transition the caregiver must
notice. Everything else is a hover or a focus ring. All of it is disabled under
`prefers-reduced-motion`.

## Honesty rules that are design rules here

- A number that has not arrived renders `—`, never a seeded constant.
- A panel fed by a scripted sequence says so in its own header.
- A subsystem that is switched off says which flag switches it on.
- The reasoning trail stays `aria-live="polite"`. Only governance and ADL alerts are
  `assertive`. This split is defect fix P1-5 and a visual redesign is exactly where it
  quietly gets lost.
