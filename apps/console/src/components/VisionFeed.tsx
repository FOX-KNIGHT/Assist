import { useState } from 'react';
import { cx } from '../lib/cx';
import { fmtInt } from '../lib/format';
import type { Detection, Telemetry } from '../lib/types';
import { Icon } from './Icon';
import { Card, Chip } from './primitives';

interface VisionFeedProps {
  frame: string | null;
  telemetry: Telemetry;
}

export function VisionFeed({ frame, telemetry }: VisionFeedProps) {
  const [naturalSize, setNaturalSize] = useState<{ w: number; h: number } | null>(null);
  const frameWidth =
    telemetry.frameWidth && telemetry.frameWidth > 0
      ? telemetry.frameWidth
      : (naturalSize?.w ?? null);
  const frameHeight =
    telemetry.frameHeight && telemetry.frameHeight > 0
      ? telemetry.frameHeight
      : (naturalSize?.h ?? null);
  const haveFrameSize =
    frameWidth !== null && frameHeight !== null && frameWidth > 0 && frameHeight > 0;

  return (
    <Card
      title="Spatial vision feed"
      className="feed"
      bodyClassName="card__body--flush"
      aside={<Icon name="crosshair" size={16} />}
    >
      <div className="feed__stage">
        <div className="feed__frame">
          {frame ? (
            <div className="feed__media">
              <img
                className="feed__img"
                src={frame}
                alt="Live camera frame from the assistant hub."
                onLoad={(e) => {
                  const img = e.currentTarget;
                  if (img.naturalWidth > 0 && img.naturalHeight > 0) {
                    setNaturalSize({ w: img.naturalWidth, h: img.naturalHeight });
                  }
                }}
              />

              {haveFrameSize && telemetry.detections.length > 0 ? (
                <div className="feed__overlay">
                  {telemetry.detections.map((d, i) => (
                    <DetectionBox
                      key={`${d.label}-${i}`}
                      detection={d}
                      frameWidth={frameWidth}
                      frameHeight={frameHeight}
                    />
                  ))}
                </div>
              ) : null}

              <Icon name="crosshair" size={26} className="reticle" />
            </div>
          ) : (
            <div className="feed__empty">
              <Icon name="video-off" size={22} />
              <p>
                No frame received yet. Frames arrive over{' '}
                <code>/ws/telemetry</code> once the vision path is running.
              </p>
            </div>
          )}
        </div>
      </div>

      <div className="feed__caption">
        <div className="feed__chips">
          <Chip>
            frame age{' '}
            {telemetry.frameAgeMs === null
              ? '—'
              : `${fmtInt(telemetry.frameAgeMs)} ms`}
          </Chip>
          <Chip icon="blur">privacy blur on hub</Chip>
          <Chip>source {telemetry.visionSource ?? '—'}</Chip>
        </div>
        <Chip
          tone={telemetry.intrinsicsDerived === true ? 'demo' : 'neutral'}
          title="Monocular depth needs real camera intrinsics. Derived intrinsics make every distance look plausible and be wrong."
        >
          intrinsics:{' '}
          {telemetry.intrinsicsDerived === null
            ? '—'
            : telemetry.intrinsicsDerived
              ? 'derived'
              : 'real'}
        </Chip>
      </div>
    </Card>
  );
}

interface DetectionBoxProps {
  detection: Detection;
  frameWidth: number;
  frameHeight: number;
}

function DetectionBox({
  detection,
  frameWidth,
  frameHeight,
}: DetectionBoxProps) {
  const left = clampPct((detection.x / frameWidth) * 100);
  const top = clampPct((detection.y / frameHeight) * 100);
  const width = clampPct((detection.width / frameWidth) * 100);
  const height = clampPct((detection.height / frameHeight) * 100);
  const hazard = detection.hazard_level >= 3;
  const labelInside = top < 8;

  let depthText = '';
  if (detection.depth_is_relative) {
    depthText = ' · rel';
  } else if (detection.depth_m !== null && Number.isFinite(detection.depth_m)) {
    depthText = detection.depth_is_trustworthy === false
      ? ` · ~${detection.depth_m.toFixed(1)} m`
      : ` · ${detection.depth_m.toFixed(1)} m`;
  }

  return (
    <div
      className={cx(
        'det',
        hazard && 'det--hazard',
        labelInside && 'det--label-inside',
      )}
      style={{
        left: `${left}%`,
        top: `${top}%`,
        width: `${width}%`,
        height: `${height}%`,
      }}
    >
      <span className="det__label">
        {detection.label}
        {depthText}
      </span>
    </div>
  );
}

function clampPct(v: number): number {
  if (!Number.isFinite(v)) return 0;
  return Math.min(100, Math.max(0, v));
}
