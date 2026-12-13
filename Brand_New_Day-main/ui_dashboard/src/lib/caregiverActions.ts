import type { IconName } from '../components/Icon';

export interface CaregiverAction {
  type: string;
  label: string;
  icon: IconName;
  variant: 'primary' | 'ghost' | 'danger' | 'ok';
}

/**
 * The four overrides /api/emergency_dispatch actually implements.
 *
 * Every one of them speaks aloud to the blind user through TTSMixer the moment
 * it lands, which is why the panel says so rather than presenting them as
 * silent remote toggles.
 */
export const CAREGIVER_ACTIONS: CaregiverAction[] = [
  {
    type: 'CAREGIVER_HALT',
    label: 'Pause routine guidance',
    icon: 'pause-circle',
    variant: 'danger',
  },
  {
    type: 'CAREGIVER_RESUME',
    label: 'Resume assistance',
    icon: 'play-circle',
    variant: 'ok',
  },
  {
    type: 'CAREGIVER_AUDIO_INIT',
    label: 'Open two-way audio',
    icon: 'phone',
    variant: 'primary',
  },
  {
    type: 'CAREGIVER_SAFE_HAVEN_ROUTE',
    label: 'Route to safe haven',
    icon: 'route',
    variant: 'ghost',
  },
];
