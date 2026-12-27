import os
import shutil
import subprocess
import sys
from env_config import env_bool, env_float, env_int   # CFG-01
import io
import math
import queue
import time
import tempfile
import threading
import numpy as np
import scipy.signal
import scipy.fft
import librosa
import warnings
warnings.filterwarnings("ignore", message="n_fft=.* is too large for input signal")
warnings.filterwarnings("ignore", message="Couldn't find ffmpeg or avconv", category=RuntimeWarning)
from pydub import AudioSegment
from pydub.playback import play as pydub_play
try:
    import sounddevice as sd
    HAS_SOUNDDEVICE = True
except Exception:
    sd = None
    HAS_SOUNDDEVICE = False
try:
    import pyttsx3
except Exception:
    pyttsx3 = None
from gtts import gTTS
from phone_audio_client import PhoneAudioClient, FORMAT_WAV, FORMAT_MP3, FORMAT_CANCEL

# S5: `from transformers import pipeline` was a bare top-level import. transformers is a heavy
# optional dependency (and pulls a torch backend for most pipelines), so on a lean edge install
# this ImportError propagated out of `import audio` → `import main` and the entire orchestrator
# refused to start — over a sentiment classifier used by one non-safety feature (Feature 62's
# NLP path, which already has a keyword fallback). Every consumer below is guarded by
# `if self.sentiment_analyzer:`, so absence must degrade, not crash.
try:
    from transformers import pipeline
    HAS_TRANSFORMERS = True
except Exception:  # ImportError, or a broken/partial transformers install
    pipeline = None
    HAS_TRANSFORMERS = False

# Note: In a production environment, you would use a pre-trained AST or YAMNet model for
# environmental sound classification. We mock the AST pipeline initialization here.
try:
    from transformers import ASTForAudioClassification, ASTFeatureExtractor
    HAS_AST = True
except Exception:
    HAS_AST = False

# Feature-request addition: real HRTF-based 3D audio. Guarded the same way as the two imports
# above, for the same reason — apply_hrtf_spatialization() checks HAS_SLAB and falls back to the
# existing ILD/ITD panner (apply_spatial_panning) if it's False, so a lean install without this
# dependency degrades to the audio behaviour that already existed, not a crash.
_masked_sd = False
try:
    if sys.platform.startswith("linux") and not os.environ.get("DISPLAY") and not os.environ.get("MPLBACKEND"):
        os.environ["MPLBACKEND"] = "Agg"
    # slab.sound imports sounddevice catching only ImportError; on headless Linux without a
    # working PortAudio runtime, sounddevice raises OSError/PortAudioError and would disable
    # MIT KEMAR HRTF convolution even though HRTF DSP requires only numpy and scipy.
    if not HAS_SOUNDDEVICE and "sounddevice" not in sys.modules:
        sys.modules["sounddevice"] = None
        _masked_sd = True
    import slab
    HAS_SLAB = True
except Exception as _slab_err:
    HAS_SLAB = False
    print(f"[TTS] `slab` unavailable ({type(_slab_err).__name__}: {_slab_err}); "
          "falling back to ILD/ITD panning.")
finally:
    if _masked_sd and sys.modules.get("sounddevice") is None:
        sys.modules.pop("sounddevice", None)

class AudioProcessor:
    def __init__(self):
        print("Initializing Advanced Acoustic DSP Engine...")
        
        # Phase 3: Hardware-Free Feature Depth - Dynamic Thresholds
        self.jitter_threshold = 0.05
        self.whisper_centroid_threshold = 3000.0
        self.is_calibrated = False

        # S5: guarded on HAS_TRANSFORMERS so this is a no-op rather than an exception path when
        # the optional dependency is absent. Feature 62 keeps working via its keyword list.
        self.sentiment_analyzer = None
        if HAS_TRANSFORMERS:
            # Lazy-loaded on first use with local_files_only=True so startup never stalls downloading models.
            self._sentiment_load_attempted = False
        else:
            self._sentiment_load_attempted = True

        if HAS_AST:
            print("Initializing Audio Spectrogram Transformer (AST)...")
            # In a real scenario, you'd load the weights here.
            # self.feature_extractor = ASTFeatureExtractor.from_pretrained("MIT/ast-finetuned-audioset-10-10-0.4593")
            # self.audio_model = ASTForAudioClassification.from_pretrained("MIT/ast-finetuned-audioset-10-10-0.4593")
            self.audio_model = None

        # Deep-scan fix: rolling analysis window for doppler_shift_velocity_modeling. See the
        # method docstring below — the caller passes 1024-sample chunks, which is nowhere near
        # enough for the frequency resolution this measurement needs.
        self._doppler_buffer = np.array([], dtype=np.float32)

    def calibrate_environment(self, ambient_buffer: np.ndarray, sample_rate: int):
        """
        Dynamically adjusts DSP thresholds based on an initial 5-second ambient noise buffer.
        """
        if len(ambient_buffer) == 0:
            return
            
        print("[AUDIO] Calibrating environment DSP thresholds...")
        # 1. Baseline Whisper Centroid
        centroids = librosa.feature.spectral_centroid(y=ambient_buffer, sr=sample_rate)
        mean_ambient_centroid = np.mean(centroids)
        # We expect a whisper to be significantly higher than ambient noise
        self.whisper_centroid_threshold = max(2000.0, mean_ambient_centroid + 1500.0)
        
        # 2. Baseline Jitter for Panic Detection
        f0, voiced_flag, _ = librosa.pyin(ambient_buffer, fmin=librosa.note_to_hz('C2'), fmax=librosa.note_to_hz('C7'), sr=sample_rate)
        f0_voiced = f0[voiced_flag]
        if len(f0_voiced) > 5:
            periods = 1.0 / f0_voiced
            mean_period = np.mean(periods)
            if mean_period > 0:
                abs_diff = np.abs(np.diff(periods))
                baseline_jitter = np.mean(abs_diff) / mean_period
                self.jitter_threshold = max(0.03, baseline_jitter + 0.02)
                
        self.is_calibrated = True
        print(f"[AUDIO] Calibrated! Jitter Thr: {self.jitter_threshold:.4f} | Whisper Centroid Thr: {self.whisper_centroid_threshold:.1f}Hz")

    def doppler_shift_velocity_modeling(self, audio_buffer: np.ndarray, sample_rate: int, baseline_pitch_hz: float,
                                         max_speed_mps: float = 40.0) -> float:
        """
        Feature 58: Calculates velocity based on horn pitch shifts (Doppler Effect).
        Takes raw audio buffer and finds dominant frequency via FFT.

        BUG-72. This used to take the single loudest FFT bin across the *entire* spectrum and
        feed it straight into the Doppler formula, with no check that the bin was anywhere near
        `baseline_pitch_hz` or that it stood above the noise floor. On ambient noise, argmax
        tends to land on some unrelated high-frequency bin; as peak_freq >> baseline_pitch_hz the
        formula's (baseline/peak) term vanishes and v_source asymptotes to `speed_of_sound`
        itself (~343 m/s) — exactly the "reports the speed of sound on a quiet desk" symptom in
        docs/progress.md. Fixed with two gates: (1) only frequencies a real source could have
        Doppler-shifted `baseline_pitch_hz` into at up to `max_speed_mps` are even considered, so
        an unrelated noise bin outside that band can never be picked; (2) the peak within that
        band must be prominent above the band's own noise floor, so a flat/non-tonal buffer
        (no horn present) reports 0.0 rather than whichever bin happens to be tallest by chance.
        `max_speed_mps=40` (144 km/h) is a generous cap for a road-hazard horn — a result outside
        it is not a faster vehicle, it is the estimator locking onto the wrong bin again.

        Deep-scan fix: BUG-72 stopped the false positives, but empirically re-testing it (feed a
        400 Hz baseline tone shifted to 430 Hz — a real ~20 m/s approach) turned up a second,
        different problem the two gates didn't touch: frequency resolution = sample_rate / N, and
        the caller (main.py's audio_ingestion_loop) passes single 1024-sample chunks — ~43 Hz
        resolution at 44.1 kHz. The entire physically-valid search band from Gate 1 (±40 m/s
        around 400 Hz) is only ~95 Hz wide, i.e. ~2 FFT bins. One bin already corresponds to
        ~33 m/s, so there is no bin for a real, moderate approach speed to land on other than
        "no shift" or "near the cap" — nothing in between is representable. A real horn at a
        realistic speed would silently read as 0.0, indistinguishable from silence. This keeps a
        short rolling buffer instead of analysing each 1024-sample chunk alone, so the FFT sees a
        longer window (resolution = 1 / window_seconds, independent of chunk size or sample rate)
        without changing the caller's cadence.
        """
        if baseline_pitch_hz <= 0:
            return 0.0
        if audio_buffer is not None and len(audio_buffer) > 0:
            self._doppler_buffer = np.concatenate([self._doppler_buffer, audio_buffer])

        # 0.25s window -> ~4 Hz resolution regardless of sample rate or the caller's chunk size,
        # comfortably enough to place a real few-m/s shift in its own bin rather than sharing one
        # with "no shift". Matches the 0.25s cadence audio_ingestion_loop already uses to emit the
        # spectrogram, so this doesn't introduce a new, unrelated timing constant.
        window_len = int(sample_rate * 0.25)
        if len(self._doppler_buffer) < window_len:
            return 0.0  # not enough history yet (e.g. just after startup) to resolve a real shift
        # Slide the window: keep the most recent `window_len` samples.
        self._doppler_buffer = self._doppler_buffer[-window_len:]
        analysis_buffer = self._doppler_buffer

        # Perform FFT to find the dominant frequency in the accumulated window
        N = len(analysis_buffer)
        yf = scipy.fft.fft(analysis_buffer)
        xf = scipy.fft.fftfreq(N, 1 / sample_rate)
        
        # Get the positive frequencies and corresponding magnitudes
        idx = np.where(xf > 0)
        magnitudes = np.abs(yf[idx])
        frequencies = xf[idx]
        
        if len(magnitudes) == 0:
            return 0.0

        speed_of_sound = 343.0 # m/s

        # Gate 1: restrict the search to the band a source could plausibly have Doppler-shifted
        # baseline_pitch_hz into. Approaching (higher freq) and receding (lower freq) bound it.
        hi_freq = baseline_pitch_hz * speed_of_sound / (speed_of_sound - max_speed_mps)
        lo_freq = baseline_pitch_hz * speed_of_sound / (speed_of_sound + max_speed_mps)
        band = (frequencies >= lo_freq) & (frequencies <= hi_freq)
        if not np.any(band):
            return 0.0

        band_magnitudes = magnitudes[band]
        band_frequencies = frequencies[band]
        peak_idx = np.argmax(band_magnitudes)
        peak_mag = band_magnitudes[peak_idx]
        peak_freq = band_frequencies[peak_idx]

        # Gate 2: prominence. A real horn tone stands well above the rest of the band; ambient
        # noise is comparatively flat, so its "peak" is barely above the band's median magnitude.
        band_floor = np.median(band_magnitudes)
        if band_floor <= 0 or peak_mag < 3.0 * band_floor:
            return 0.0

        # Gate 3 (BUG-73): the peak must be ACOUSTICALLY REAL, not merely the tallest thing in an
        # empty band.
        #
        # Gates 1 and 2 are both purely RELATIVE — a band and a ratio. On a buffer whose energy
        # lies outside the band entirely (a DC offset, a rumble, a hard-clipped line), what is
        # left inside the band is spectral leakage and float noise, and one leakage bin sitting
        # 3x above the median of the other leakage bins passes Gate 2 comfortably. Measured
        # before this gate: a constant 1e-4 DC offset — inaudible, not a sound at all — reported
        # **36.7 m/s**, a lorry bearing down at 132 km/h.
        #
        # Converting the peak back to the time-domain amplitude it implies makes the test
        # absolute and scale-aware: a coherent tone of amplitude A across N samples concentrates
        # into a bin of magnitude ~A*N/2. 0.01 is about -40 dBFS — far below any car horn that
        # matters, far above leakage from a signal with no real tone in the band.
        implied_amplitude = 2.0 * peak_mag / max(1, N)
        if implied_amplitude < 0.01:
            return 0.0

        # Formula: v_source = speed_of_sound * (1 - (f_baseline / f_observed))
        # If peak_freq is near baseline, velocity is 0.
        if peak_freq == 0:
            return 0.0
            
        v_source = speed_of_sound * (1 - (baseline_pitch_hz / peak_freq))
        return float(np.clip(v_source, -max_speed_mps, max_speed_mps))

    def acoustic_slam_mapping(self, emitted_pulse: np.ndarray, recorded_echo: np.ndarray, sample_rate: int,
                               min_distance_m: float = 0.15) -> float:
        """
        Feature 60: Passive echolocation to map walls using Cross-Correlation.
        Returns distance in meters, or float('inf') when no confident echo is found.

        Requires a genuine emitted reference pulse and a *separately captured* echo recording.
        Correlating two slices of the same passively-recorded buffer against each other is not
        an echo measurement — see BUG-72 in main.py's audio loop, which did exactly that (no
        pulse-emission subsystem exists in this repo to feed it a real pair) and is now gated off
        rather than calling this with fabricated input.

        BUG-72 also fixed two problems in the DSP itself, both of which surface as an
        implausibly close "wall": (1) direct-path leakage — the emitted pulse reaching the mic
        without reflecting off anything — is always the loudest thing in the correlation and
        always near lag 0, so it beat any genuine, weaker, later echo essentially every time;
        excluded now via `min_distance_m`, the closest a real reflecting surface could plausibly
        be. (2) any peak, however small relative to the correlation's own noise floor, was
        trusted — a `recorded_echo` with no real reflection in it still has *some* maximum by
        chance. Both together are why a quiet desk reported a wall at ~1 cm.
        """
        if len(emitted_pulse) == 0 or len(recorded_echo) == 0:
            return float('inf')

        try:
            # Perform cross-correlation to find the delay
            correlation = scipy.signal.correlate(recorded_echo, emitted_pulse, mode='full')
            lags = scipy.signal.correlation_lags(len(recorded_echo), len(emitted_pulse), mode='full')

            speed_of_sound = 343.0 # m/s

            # Direct-path exclusion: a peak any sooner than the round trip to min_distance_m is
            # speaker-to-mic leakage, not a wall.
            min_delay_samples = math.ceil((2.0 * min_distance_m / speed_of_sound) * sample_rate)
            valid = lags > max(0, min_delay_samples)
            if not np.any(valid):
                return float('inf')  # No valid echo detected

            candidate_corr = correlation[valid]
            candidate_lags = lags[valid]

            peak_idx = np.argmax(candidate_corr)
            peak_val = candidate_corr[peak_idx]
            delay_samples = candidate_lags[peak_idx]

            # Prominence gate: a genuine echo stands out from the correlation's own noise floor.
            floor = np.median(np.abs(candidate_corr))
            if floor <= 0 or peak_val < 4.0 * floor:
                return float('inf')  # no confident echo — not "nothing there", just not measured

            delay_seconds = delay_samples / sample_rate

            # Distance = (Speed * Time) / 2 (round trip)
            distance = (speed_of_sound * delay_seconds) / 2.0
            return distance
        except Exception as e:
            print(f"[AUDIO DSP Error] acoustic_slam_mapping failed: {e}")
            return float('inf')

    def acoustic_honk_filtering(self, audio_buffer: np.ndarray, sample_rate: int, min_freq: float = 300.0, max_freq: float = 600.0) -> np.ndarray:
        """
        Feature 61: Acoustic Honk-Filtering.
        Applies a Band-Stop (Notch) IIR Filter to suppress typical horn frequencies.
        """
        if len(audio_buffer) == 0:
            return audio_buffer
            
        # Design a bandstop filter (e.g., Butterworth)
        nyquist = 0.5 * sample_rate
        low = min_freq / nyquist
        high = max_freq / nyquist
        
        # If frequencies are out of bounds, just return original
        if low <= 0 or high >= 1:
            return audio_buffer
            
        b, a = scipy.signal.butter(4, [low, high], btype='bandstop')
        filtered_audio = scipy.signal.lfilter(b, a, audio_buffer)
        return filtered_audio

    def detect_verbal_aggression(self, text: str) -> bool:
        """Analyzes transcriptions to detect hostile intent (Feature 62)."""
        if not text:
            return False
            
        # Phase 2: Recalibrate Verbal Aggression - removed neutral/warning words like "hey", "careful", "blind"
        aggression_keywords = ["idiot", "back off", "stupid", "shut up", "get out of the way", "dumb"]
        
        if self.sentiment_analyzer is None and not self._sentiment_load_attempted and HAS_TRANSFORMERS:
            self._sentiment_load_attempted = True
            try:
                local_only = not env_bool("RAG_ONLINE_MODEL_DOWNLOAD", False)
                self.sentiment_analyzer = pipeline(
                    "sentiment-analysis",
                    model="distilbert-base-uncased-finetuned-sst-2-english",
                    local_files_only=local_only,
                )
            except Exception as e:
                print(f"[AUDIO NLP] Optional sentiment model unavailable ({type(e).__name__}: {e}); using keyword list.")
                self.sentiment_analyzer = None

        if self.sentiment_analyzer:
            try:
                result = self.sentiment_analyzer(text)[0]
                if result['label'] == 'NEGATIVE' and result['score'] > 0.85:
                    print(f"[AUDIO NLP] Hostile Intent Detected! NLP Score: {result['score']:.2f} | Text: '{text}'")
                    return True
            except Exception as e:
                pass
                
        text_lower = text.lower()
        keyword_hits = sum(1 for word in aggression_keywords if word in text_lower)
        if keyword_hits >= 1:
            print(f"[AUDIO NLP] Aggression/Warning Keyword Detected! Text: '{text}'")
            return True
            
        return False

    def user_bio_vocal_panic_detection(self, audio_buffer: np.ndarray, sample_rate: int) -> bool:
        """
        Feature 63: Analyzes vocal tremors for panic.
        Replaced slow librosa.pyin with a fast Zero-Crossing Rate (ZCR) variance check
        suitable for real-time 30FPS streaming.
        """
        if len(audio_buffer) < 256:
            return False
        min_samples = max(256, int(0.25 * max(8000, int(sample_rate))))
        buf = np.asarray(audio_buffer, dtype=np.float32).reshape(-1)
        prev = getattr(self, "_panic_buffer", None)
        if prev is None or getattr(self, "_panic_sr", None) != sample_rate:
            combined = buf
        else:
            combined = np.concatenate((prev, buf))
        if len(combined) > min_samples * 2:
            combined = combined[-min_samples * 2:]
        self._panic_buffer = combined
        self._panic_sr = sample_rate
        if len(combined) < min_samples:
            return False

        rms = float(np.sqrt(np.mean(combined ** 2)))
        if rms < 0.02:
            return False

        # Fast ZCR calculation
        zcr = librosa.feature.zero_crossing_rate(combined)[0]
        if len(zcr) < 5:
            return False
            
        # Variance in ZCR acts as a fast proxy for vocal tremor/jitter
        zcr_variance = np.var(zcr)
        
        if zcr_variance > (self.jitter_threshold * 0.1): 
            print(f"[AUDIO PANIC] CRITICAL: Bio-Vocal Tremor Detected! ZCR Var: {zcr_variance:.4f}. Triggering Guardian Angel Protocol!")
            return True
            
        return False

    def medical_distress_audio_detection(self, audio_buffer: np.ndarray, sample_rate: int) -> bool:
        """
        Feature 66: [MOCK] Detects choking or falling impacts.
        Uses a mock classification structure (would use AST/YAMNet in prod).
        """
        if len(audio_buffer) == 0:
            return False
            
        try:
            # Mocking AST/YAMNet integration:
            # 1. Resample to 16kHz if needed
            # 2. Extract Mel Spectrogram
            # 3. Pass through self.audio_model
            # 4. Check if top-k classes include "Glass breaking", "Fall", or "Choking".
            
            # For the mock, we simulate high energy bursts as potential impacts
            rms_energy = np.sqrt(np.mean(audio_buffer**2))
            if rms_energy > 0.8: # Very loud sudden noise
                # Check spectral centroid and zero crossing rate to differentiate sharp impact from loud bass/wind
                centroids = librosa.feature.spectral_centroid(y=audio_buffer, sr=sample_rate)
                mean_centroid = np.mean(centroids)
                zcr = librosa.feature.zero_crossing_rate(audio_buffer)
                mean_zcr = np.mean(zcr)
                
                # Sharp impacts typically have high centroids AND high zero-crossing rates
                if mean_centroid > 2500.0 and mean_zcr > 0.15:
                    print(f"[AUDIO] MEDICAL DISTRESS (CRITICAL FALL/IMPACT) DETECTED! Centroid: {mean_centroid:.1f}Hz, ZCR: {mean_zcr:.2f}. Initiating SOS Protocol.")
                    return True
                
            return False
        except Exception as e:
            print(f"[AUDIO DSP Error] medical_distress_audio_detection failed: {e}")
            return False

    def acoustic_footprint_biometrics(self, audio_buffer: np.ndarray, sample_rate: int, known_mfcc_db: dict) -> str:
        """
        Feature 67: Matches footstep audio to known profiles using MFCCs and Cosine Similarity.
        """
        if len(audio_buffer) == 0 or not known_mfcc_db:
            return "Unknown footsteps detected."
            
        # Extract MFCCs
        mfccs = librosa.feature.mfcc(y=audio_buffer, sr=sample_rate, n_mfcc=13)
        # Flatten or average MFCCs over time to get a single feature vector
        mfcc_mean = np.mean(mfccs, axis=1)
        
        best_match = None
        highest_similarity = -1.0
        
        for name, profile_mfcc in known_mfcc_db.items():
            # Calculate cosine similarity
            dot_product = np.dot(mfcc_mean, profile_mfcc)
            norm_a = np.linalg.norm(mfcc_mean)
            norm_b = np.linalg.norm(profile_mfcc)
            if norm_a == 0 or norm_b == 0:
                continue
            similarity = dot_product / (norm_a * norm_b)
            
            if similarity > highest_similarity:
                highest_similarity = similarity
                best_match = name
                
        if highest_similarity > 0.85: # Threshold for a match
            return f"Audio Match: Footstep footprint matches known profile: {best_match}."
            
        return "Unknown footsteps detected."
        
    def whisper_detection(self, audio_buffer: np.ndarray, sample_rate: int) -> str:
        """
        Feature 69: Detects malicious whispering based on low volume and specific spectral centroid.
        """
        if len(audio_buffer) == 0:
            return "Audio environment secure."
            
        rms_energy = np.sqrt(np.mean(audio_buffer**2))
        # Whispers are unvoiced, so they have higher spectral centroid (more high frequencies)
        centroids = librosa.feature.spectral_centroid(y=audio_buffer, sr=sample_rate)
        mean_centroid = np.mean(centroids)
        bandwidths = librosa.feature.spectral_bandwidth(y=audio_buffer, sr=sample_rate)
        mean_bandwidth = np.mean(bandwidths)
        
        # Unvoiced whispers have low energy, high centroid, AND wide spectral bandwidth (noise-like)
        if 0.005 < rms_energy < 0.15 and mean_centroid > self.whisper_centroid_threshold and mean_bandwidth > 1500.0:
            return "WARNING: quiet speech detected nearby."
            
        return "Audio environment secure."
        
    def acoustic_material_spectrogram(self, audio_buffer: np.ndarray, sample_rate: int) -> str:
        """
        Feature 59: Acoustic Material Spectrogram
        Estimates the mass/type of approaching vehicle from engine frequencies.
        """
        if len(audio_buffer) == 0:
            return "unknown"
            
        # Mock AST functionality using spectral centroid
        centroids = librosa.feature.spectral_centroid(y=audio_buffer, sr=sample_rate)
        mean_centroid = np.mean(centroids)
        
        # Heavy trucks typically have lower rumbling frequencies
        if mean_centroid < 800.0:
            return "Heavy Vehicle (Truck/Bus)"
        elif mean_centroid < 1500.0:
            return "Medium Vehicle (Car)"
        else:
            return "Light Vehicle (Scooter/Bike)"

    # Feature 65: Speaker Diarization Target Lock
    def speaker_diarization_lock(self, audio_buffer: np.ndarray, sample_rate: int,
                                 frame_ms: int = 30) -> dict:
        """Feature 65: isolates one aggressive voice out of a loud crowd.

        Full neural diarization needs a model we do not ship. What is genuinely computable here
        is the part that matters for a target lock: segment the buffer, take each segment's
        pitch and spectral timbre, cluster them, and report the *dominant* speaker's profile plus
        how much of the buffer they occupy. Once locked, `matches_locked_speaker` lets the caller
        keep following that one voice across later buffers while a crowd talks over it.

        Returns `speaker_count` as an estimate, never as a fact — the label says `estimated`.
        """
        idle = {"speaker_count": 0, "dominant_share": 0.0, "locked": False,
                "profile": None, "note": "No speech energy in buffer."}
        if len(audio_buffer) == 0:
            return idle

        buf = np.asarray(audio_buffer, dtype=np.float32)
        hop = max(1, int(sample_rate * frame_ms / 1000.0))
        segments = [buf[i:i + hop] for i in range(0, len(buf) - hop + 1, hop)]
        if len(segments) < 3:
            return idle

        profiles = []
        for seg in segments:
            rms = float(np.sqrt(np.mean(seg ** 2)))
            if rms < 0.01:  # silence between utterances is not a speaker
                continue
            centroid = float(np.mean(librosa.feature.spectral_centroid(y=seg, sr=sample_rate)))
            rolloff = float(np.mean(librosa.feature.spectral_rolloff(y=seg, sr=sample_rate)))
            profiles.append((centroid, rolloff, rms))

        if not profiles:
            return idle

        # Cluster on the centroid axis with a fixed bandwidth. Two speakers whose vocal tracts
        # differ enough to matter are separated by well over 250 Hz of spectral centroid.
        centroids = np.array([p[0] for p in profiles])
        order = np.argsort(centroids)
        clusters: list[list[int]] = [[int(order[0])]]
        for idx in order[1:]:
            if centroids[idx] - centroids[clusters[-1][-1]] > 250.0:
                clusters.append([int(idx)])
            else:
                clusters[-1].append(int(idx))

        dominant = max(clusters, key=len)
        share = len(dominant) / float(len(profiles))
        profile = {
            "centroid_hz": round(float(np.mean([profiles[i][0] for i in dominant])), 1),
            "rolloff_hz": round(float(np.mean([profiles[i][1] for i in dominant])), 1),
            "rms": round(float(np.mean([profiles[i][2] for i in dominant])), 4),
        }

        self.locked_speaker_profile = profile
        return {
            "speaker_count": len(clusters),
            "dominant_share": round(share, 3),
            "locked": True,
            "profile": profile,
            "note": f"Estimated {len(clusters)} speaker(s); locked onto the dominant voice.",
        }

    def matches_locked_speaker(self, audio_buffer: np.ndarray, sample_rate: int,
                               tolerance_hz: float = 300.0, frame_ms: int = 30) -> bool:
        """Feature 65 companion: is the currently-speaking voice the one we locked onto?

        The centroid must be measured over the *same* segment length the lock used. Measuring it
        over the whole buffer instead shifts the value by hundreds of Hz purely from the analysis
        window, so an identical voice would fail to match itself.
        """
        profile = getattr(self, "locked_speaker_profile", None)
        if not profile or len(audio_buffer) == 0:
            return False
        centroid = self._segmented_centroid(audio_buffer, sample_rate, frame_ms)
        if centroid is None:
            return False
        return abs(centroid - profile["centroid_hz"]) <= tolerance_hz

    @staticmethod
    def _segmented_centroid(audio_buffer: np.ndarray, sample_rate: int,
                            frame_ms: int = 30) -> float | None:
        """Mean spectral centroid over fixed-length voiced segments (shared by Feature 65)."""
        buf = np.asarray(audio_buffer, dtype=np.float32)
        hop = max(1, int(sample_rate * frame_ms / 1000.0))
        values = []
        for i in range(0, len(buf) - hop + 1, hop):
            seg = buf[i:i + hop]
            if float(np.sqrt(np.mean(seg ** 2))) < 0.01:
                continue
            values.append(float(np.mean(
                librosa.feature.spectral_centroid(y=seg, sr=sample_rate))))
        return float(np.mean(values)) if values else None

    # Feature 68: Wind Noise Cancellation
    def wind_noise_cancellation(self, stereo_buffer: np.ndarray, sample_rate: int) -> np.ndarray:
        """Feature 68: subtracts wind buffeting using the two microphones.

        Wind noise is the one signal that is genuinely *uncorrelated* between two spaced mics —
        it is turbulence at each grille, not a sound arriving from a direction. Speech and traffic
        are correlated. So the mid channel (L+R)/2 keeps the real acoustic scene and attenuates
        the wind by ~3 dB for free; we then high-pass at 120 Hz because wind energy is
        overwhelmingly below that, and traffic/voice content the user needs is above it.

        Falls back to a high-pass alone on a mono buffer, which still helps but cannot exploit
        decorrelation — the docstring is the honest statement of that difference.
        """
        buf = np.asarray(stereo_buffer, dtype=np.float32)
        if buf.size == 0:
            return buf

        if buf.ndim == 2 and buf.shape[1] >= 2:
            mid = (buf[:, 0] + buf[:, 1]) / 2.0
        else:
            mid = buf.reshape(-1)

        nyquist = 0.5 * sample_rate
        cutoff = 120.0 / nyquist
        if not (0.0 < cutoff < 1.0):
            return mid
        b, a = scipy.signal.butter(4, cutoff, btype='highpass')
        return scipy.signal.lfilter(b, a, mid).astype(np.float32)

    def wind_level(self, stereo_buffer: np.ndarray, sample_rate: int) -> float:
        """Feature 68 companion: 0..1 estimate of how wind-dominated the buffer is.

        Used to decide whether to *tell* the user their audio guidance is degraded — the ladder
        in Principle 1 says a capability loss the user cannot perceive must be announced.
        """
        buf = np.asarray(stereo_buffer, dtype=np.float32)
        if buf.size == 0:
            return 0.0
        mono = buf.mean(axis=1) if buf.ndim == 2 else buf.reshape(-1)
        total = float(np.sum(mono ** 2))
        if total <= 0.0:
            return 0.0
        nyquist = 0.5 * sample_rate
        cutoff = min(0.99, 120.0 / nyquist)
        b, a = scipy.signal.butter(4, cutoff, btype='lowpass')
        low = scipy.signal.lfilter(b, a, mono)
        return float(min(1.0, np.sum(low ** 2) / total))

    # Feature 70: Phased Array Acoustic Beamforming
    def beamform(self, multichannel_buffer: np.ndarray, sample_rate: int,
                 steer_angle_deg: float, mic_spacing_m: float = 0.15) -> np.ndarray:
        """Feature 70: delay-and-sum beamforming — points the mic array like a torch.

        For a linear array with `mic_spacing_m` between elements, a wavefront from
        `steer_angle_deg` reaches element n later than element 0 by
        `n * spacing * sin(theta) / c`. Delaying each channel by the negative of that and summing
        makes signals from theta add coherently while everything else partially cancels. This is
        the real algorithm, not an approximation of it — the limitation is physical (two mics on a
        headset give a broad beam, not a laser) rather than algorithmic.
        """
        buf = np.asarray(multichannel_buffer, dtype=np.float32)
        if buf.size == 0:
            return buf
        if buf.ndim == 1:
            return buf  # a single element cannot form a beam

        n_samples, n_mics = buf.shape
        speed_of_sound = 343.0
        theta = math.radians(steer_angle_deg)

        summed = np.zeros(n_samples, dtype=np.float64)
        for n in range(n_mics):
            delay_s = (n * mic_spacing_m * math.sin(theta)) / speed_of_sound
            shift = int(round(delay_s * sample_rate))
            channel = buf[:, n]
            if shift > 0:
                aligned = np.concatenate([channel[shift:], np.zeros(shift, dtype=np.float32)])
            elif shift < 0:
                aligned = np.concatenate([np.zeros(-shift, dtype=np.float32), channel[:shift]])
            else:
                aligned = channel
            summed += aligned

        return (summed / float(n_mics)).astype(np.float32)

    # Feature 77: Voice-Activity Detection (VAD)
    def voice_activity_detection(self, audio_buffer: np.ndarray, sample_rate: int) -> bool:
        """Feature 77: is the *user* talking right now? If so, the TTS must not speak over them.

        Energy alone is not enough — a passing bus is loud and is not the user. Speech is
        distinguished by having its energy in the voice band with a moderate zero-crossing rate;
        broadband noise sits far higher, a rumble far lower. All three conditions must hold, which
        is what stops the assistant muting itself in traffic (the exact place it must not go
        quiet).

        This replaces the bare `rms > 0.05` check that `main.audio_ingestion_loop` used inline.
        """
        buf = np.asarray(audio_buffer, dtype=np.float32)
        if buf.size == 0:
            return False

        rms = float(np.sqrt(np.mean(buf ** 2)))
        if rms < 0.02:
            return False

        zcr = float(np.mean(librosa.feature.zero_crossing_rate(buf)))
        if not (0.02 <= zcr <= 0.28):
            return False

        # Voice band energy ratio (roughly 85 Hz – 3.5 kHz over the whole spectrum).
        spectrum = np.abs(scipy.fft.rfft(buf))
        freqs = scipy.fft.rfftfreq(len(buf), 1.0 / sample_rate)
        total = float(np.sum(spectrum))
        if total <= 0.0:
            return False
        band = float(np.sum(spectrum[(freqs >= 85.0) & (freqs <= 3500.0)]))
        return (band / total) > 0.55

    def deceptive_proxemics_tracker(self, stereo_audio_buffer: np.ndarray, sample_rate: int) -> bool:
        """
        Feature 64: Deceptive Proxemics Tracker
        Tracks stereo audio width to detect if a voice remains unnaturally close.
        """
        if len(stereo_audio_buffer) == 0 or stereo_audio_buffer.ndim < 2:
            return False
            
        # Calculate Interaural Time Difference (ITD)
        left_ch = stereo_audio_buffer[:, 0]
        right_ch = stereo_audio_buffer[:, 1]
        
        correlation = scipy.signal.correlate(left_ch, right_ch, mode='full')
        peak_idx = np.argmax(correlation)
        lag = peak_idx - (len(left_ch) - 1)
        
        rms_left = np.sqrt(np.mean(left_ch**2))
        rms_right = np.sqrt(np.mean(right_ch**2))
        avg_rms = (rms_left + rms_right) / 2.0
        
        # If very close (loud) and centered (low lag)
        if avg_rms > 0.4 and abs(lag) < 5:
            print("[AUDIO DSP] Proxemics Warning: Sound source is unnaturally close and tracking!")
            return True
            
        return False

# UX-01: base speech rate in words per minute for the offline (pyttsx3) engine. See TTSMixer's
# constructor for why the default is 150 rather than pyttsx3's 200.
SPEECH_RATE_WPM = env_int("SPEECH_RATE_WPM", 150)

# HAZARD-02: spoken guidance is PERISHABLE.
#
# The queue is FIFO and each utterance takes ~1-2 s to speak, so a burst of hazards builds a
# backlog that is played out in order long after the scene changed. Observed live: a run of
# "STOP. SOMETHING AHEAD." queued faster than it could be spoken, so the user would have been
# hearing warnings about frames from many seconds earlier — the exact failure the whole
# forward-prediction and frame-conflation machinery exists to prevent, reintroduced at the last
# hop before the ear.
#
# An utterance older than this is dropped unspoken. That is safe precisely BECAUSE it is stale:
# if the hazard is still there, the current frame has already queued a fresh warning about it;
# if it is gone, speaking it is worse than silence.
import speech_arbiter                                    # SAFETY-01

SPEECH_MAX_QUEUE_AGE_S = env_float("SPEECH_MAX_QUEUE_AGE_S", 2.0)

# When a warning at this urgency or above arrives, everything queued BELOW it is discarded. A
# critical warning must not wait behind routine chatter, and the routine chatter it displaces
# described an older frame anyway.
SPEECH_PREEMPT_URGENCY = env_int("SPEECH_PREEMPT_URGENCY", 4)


class _MacSayEngine:
    """Offline macOS speech engine backed by `/usr/bin/say` (no pyobjc/ffmpeg dependency)."""

    def __init__(self, rate: int = 150):
        self._rate = rate
        self._volume = 0.7
        self._voice = None
        self._queued: list[tuple[str, str]] = []
        self._voices = self._discover_voices()

    @staticmethod
    def _discover_voices():
        discovered = []
        try:
            res = subprocess.run(["say", "-v", "?"], capture_output=True, text=True, timeout=5)
            for line in (res.stdout or "").splitlines():
                parts = line.split()
                if not parts:
                    continue
                name = parts[0]
                if "en_" in line or name in ("Samantha", "Daniel", "Alex", "Karen", "Moira", "Tessa"):
                    discovered.append(type("V", (), {"id": name, "name": name, "gender": ""})())
                if len(discovered) >= 12:
                    break
        except Exception:
            pass
        if not discovered:
            for name in ("Samantha", "Daniel", "Alex"):
                discovered.append(type("V", (), {"id": name, "name": name, "gender": ""})())
        return discovered

    def setProperty(self, prop: str, val):
        if prop == "rate":
            self._rate = int(val)
        elif prop == "volume":
            self._volume = max(0.0, min(1.0, float(val)))
        elif prop == "voice":
            self._voice = str(val)
        elif prop == "pitch":
            raise KeyError("unknown property pitch")

    def getProperty(self, prop: str):
        if prop == "voices":
            return self._voices
        if prop == "rate":
            return self._rate
        if prop == "volume":
            return self._volume
        if prop == "voice":
            return self._voice
        raise KeyError(f"unknown property {prop}")

    def save_to_file(self, text: str, filename: str):
        self._queued.append((str(text), str(filename)))

    def runAndWait(self):
        pending, self._queued = self._queued, []
        for text, out_path in pending:
            cmd = ["say", "-r", str(self._rate), "-o", out_path, "--data-format=LEI16@22050"]
            if self._voice:
                cmd.extend(["-v", self._voice])
            cmd.extend(["--", text])
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)


class TTSMixer:
    def __init__(self):
        self._queue_lock = threading.RLock()
        self._active_playback_proc = None
        self._shutdown_event = threading.Event()
        # Fallback offline engine: prefer native `_MacSayEngine` on macOS (avoids AppKit main-thread
        # hazards with pyttsx3/nsss). On Windows/Linux, create pyttsx3 strictly on `_speech_worker`
        # (COM apartment safety on SAPI5).
        self.offline_engine = None
        self._use_pyttsx3_worker = False
        if sys.platform == "darwin" and shutil.which("say"):
            self.offline_engine = _MacSayEngine(rate=SPEECH_RATE_WPM)
            print("[TTS] Using native macOS `say` WAV offline speech engine.")
        elif pyttsx3 is not None:
            # Construct and own pyttsx3 strictly inside `_speech_worker` so COM/SAPI5 on Windows
            # stays apartment-safe on a single thread.
            self._use_pyttsx3_worker = True
            self._diagnose_audio_output()
        if not shutil.which("ffmpeg"):
            print("[TTS] Note: `ffmpeg` not found on PATH; online gTTS MP3 decoding will require ffmpeg.")

        # BUG-79 fix: this used to be the tail end of _diagnose_audio_output() below, which has
        # two early `return`s (no voices installed; Linux with no aplay/paplay) for exactly the
        # two failure modes it exists to detect. Whenever either fired, control never reached this
        # setup, so _speech_queue/_speech_thread were never created — and the very next call to
        # play_spatial_audio() would hit `self._speech_queue.put_nowait(...)` on an object that
        # never got one: AttributeError, not "logged a warning and stayed silent". That crashes
        # process_video_frame() outright (see main.py's `except Exception` around the frame
        # pipeline), turning a machine with a real audio problem into one with a dead pipeline —
        # exactly backwards from what a diagnostic should do. This queue/worker must exist
        # unconditionally: _speech_worker already handles self.offline_engine is None gracefully
        # (prints instead of speaking), so there is no case where skipping this setup helps.
        #
        # BUG-8 fix (original): pyttsx3's runAndWait() blocks for the full duration of the
        # utterance. Every caller used to hit it on the asyncio event loop, stalling the entire
        # hot path (frame processing, UDP hub, Rust heartbeat) for seconds at a time. All speech
        # now goes through a single serialized worker thread so the event loop never blocks.
        self._speech_queue: "queue.Queue[tuple[str, int]]" = queue.Queue(maxsize=32)
        # SAFETY-01: owns the frame-freshness policy. See speech_arbiter for why supersession is
        # the question asked rather than raw frame age.
        self._arbiter = speech_arbiter.Arbiter()
        # SAFETY-02: last measured freshness at the moment speech actually started. None until an
        # utterance with capture provenance has been spoken — never 0, which would read as
        # "perfectly fresh".
        self.last_playback_frame_age_ms: "float | None" = None
        self.last_playback_queue_wait_ms: "float | None" = None
        self._speech_thread = threading.Thread(
            target=self._speech_worker, name="TTSMixer-speech", daemon=True
        )
        self._speech_thread.start()

        # Feature-request addition: base rate for dynamic_emotional_prosody's urgency scaling,
        # and the currently-applied gender preference (for status reporting only — gTTS has no
        # concept of it). set_voice_profile() is the only thing that changes either.
        self.base_speech_rate = SPEECH_RATE_WPM   # UX-01, see setProperty above
        # VOICE-05: the same treatment `base_speech_rate` already had. Without it,
        # dynamic_emotional_prosody recomputed volume from a hardcoded 0.7 on every utterance, so
        # a user-requested volume applied once and then silently reverted — exactly the failure
        # that constant's own docstring records having fixed for RATE, left in place for volume.
        self.base_volume = 0.7
        self.voice_gender_pref = "any"
        self.verbosity_mode = "descriptive"  # or "concise" — see apply_military_compression

        # Feature-request addition: STRICT PHONE AUDIO ROUTING.
        # AUDIO_OUTPUT_TARGET: "laptop" (default), "phone", or "both".
        #
        # Deliberately NOT defaulting to "phone" despite that being the literal, repeated
        # request: this codebase's own verified state is "laptop" — the offline/pyttsx3 path was
        # independently re-tested this session (BUG-79) and the online/gTTS path was fixed this
        # session (BUG-80); both are proven, in this sandbox, to actually produce sound. The new
        # phone path (PhoneAudioClient here, GuidanceAudioPlayer.kt on the phone) is written
        # against both sides' real, matching wire format and the Python half has real passing
        # tests (tests/test_phone_audio_client.py) — but the Kotlin half cannot be compiled or
        # run anywhere in this pipeline's development so far, no Android SDK having been
        # available at any point. Shipping "phone" as the default would mean a blind user's
        # ONLY guidance channel is code nobody has run. Flip this once it is verified on the
        # actual device — at that point "phone" or "both" is a one-line config change, not a
        # code change.
        #
        # AUDIO-04, this pass: the default moves from "laptop" to "both", not to "phone".
        #
        # The architecture this system is built to is explicit that the phone is the audio output
        # device -- a laptop in a rucksack has no speaker the user is wearing. Leaving the default
        # at "laptop" meant the phone channel was dead on every machine that did not know to set an
        # environment variable, which is the literal reported symptom ("sound is not playing on the
        # phone"): not a broken pipeline, an unreached one.
        #
        # "both" rather than "phone" is the deliberate part. The original reason was that the
        # phone half was Kotlin nothing had ever compiled; that reason expired on 2026-09-01, when
        # the app was built, installed on a Galaxy S23 FE and observed accepting a connection and
        # playing a clip through MediaPlayer end to end (AudioPlaybackServer's docstring records
        # the evidence).
        #
        # The default stays "both" anyway, for a reason the first pass had not yet learned: what
        # actually failed here was not the Kotlin. It was that the APK on the phone was months
        # older than the source and contained no audio server at all, while every laptop-side
        # check reported the link healthy. "Verified on hardware" is a statement about one build
        # on one device on one day, and the thing between that and a walking user is whoever last
        # ran `flutter build apk`. With "both", a phone that is stale, uninstalled, unplugged or
        # simply not running capture degrades to the laptop still speaking rather than to silence.
        # Set AUDIO_OUTPUT_TARGET=phone deliberately, when the laptop echo is what you want gone.
        self.audio_output_target = os.environ.get("AUDIO_OUTPUT_TARGET", "both").strip().lower()
        if self.audio_output_target not in ("laptop", "phone", "both"):
            print(f"[TTS] AUDIO_OUTPUT_TARGET='{self.audio_output_target}' not recognised "
                  f"(use laptop/phone/both); defaulting to 'both'.")
            self.audio_output_target = "both"
        self.phone_audio_client = PhoneAudioClient()

        # AUDIO-03: probe the phone link once, here, and say plainly what is wrong if it is down.
        # The failure this replaces was invisible: send_clip() returns False by contract, the
        # worker prints one line per utterance, and nothing at startup ever said the channel had
        # never been up at all. Never fatal -- the phone connecting five minutes into a walk is an
        # expected event, and send_clip() reconnects on its own.
        if self.audio_output_target in ("phone", "both"):
            # AUDIO-11: probe() now requires the phone to HOLD the connection, not merely to let
            # adb accept it locally. The old check passed for a whole session against an APK that
            # had no audio server in it at all, so this line is worded to claim only what was
            # actually established: the socket reached something on the phone. Whether a human
            # heard anything is still only knowable from the room.
            if self.phone_audio_client.probe():
                print(f"[TTS] Phone guidance-audio link UP at "
                      f"{self.phone_audio_client.host}:{self.phone_audio_client.port} "
                      f"(phone held the connection open; audible playback is not proven from "
                      f"this end).")
            else:
                print(f"[TTS] *** Phone guidance-audio link DOWN at "
                      f"{self.phone_audio_client.host}:{self.phone_audio_client.port} "
                      f"({self.phone_audio_client.last_error}). ***")
                print("[TTS] Wired: start capture in the phone app, then run "
                      "`adb forward tcp:9101 tcp:9001` on this machine.")
                print("[TTS] Wireless: enable wireless mode in the app and set "
                      "PHONE_AUDIO_HOST=<phone-ip> PHONE_AUDIO_PORT=9001.")
                print("[TTS] Guidance will still play on this laptop; it will start reaching the "
                      "phone automatically as soon as the link comes up.")

        # Feature-request addition: load the real, measured MIT KEMAR HRTF dataset once, here —
        # not per-utterance — since loading involves decompressing bundled data. Never raises:
        # this is the same _diagnose_audio_output-style "check now, degrade later" pattern the
        # rest of this constructor already uses, and apply_hrtf_spatialization() below checks
        # self._hrtf before every use, falling back to apply_spatial_panning if it's None for
        # any reason (dependency missing, corrupt data, anything).
        self._hrtf = None
        if HAS_SLAB:
            try:
                self._hrtf = slab.HRTF.kemar()
                print(f"[TTS] Loaded real HRTF dataset: {self._hrtf.n_sources} measured "
                      f"source positions (MIT KEMAR).")
            except Exception as e:
                print(f"[TTS] HRTF dataset failed to load ({e}); "
                      f"falling back to ILD/ITD-only panning (apply_spatial_panning).")
        else:
            print("[TTS] `slab` not installed; falling back to ILD/ITD-only panning "
                  "(apply_spatial_panning). Run `pip install slab` for real 3D audio.")

    def _diagnose_audio_output(self):
        """Deep-scan fix. `runAndWait()` can — and, verified empirically, does — return with no
        exception at all while producing zero audible sound: pyttsx3's espeak driver shells out to
        an external player (`aplay` on Linux) and does not check whether that succeeded, so a
        missing player is silently swallowed. This is a real, previously-invisible cause of
        "the guidance pipeline is computing everything correctly and the logs say speech was
        queued, but I never hear anything" — the single most safety-relevant question this system
        can fail silently on, so it gets checked loudly at startup rather than left for a user to
        discover by not hearing an alert they needed. Best-effort and platform-specific: it cannot
        prove audio *will* play (that depends on OS output-device configuration this process can't
        see), only rule out the specific failure modes that are checkable from here.
        """
        import platform
        import shutil
        try:
            voices = self.offline_engine.getProperty('voices') or []
        except Exception:
            voices = []
        if not voices:
            print("[TTS DIAGNOSTIC] *** WARNING: pyttsx3 reports ZERO installed voices. ***")
            print("[TTS DIAGNOSTIC] Every spoken alert in this system — including SOS and fall "
                  "detection — will silently produce no audio. On Windows: Settings > Time & "
                  "Language > Speech, confirm a voice is installed. On Linux: install "
                  "espeak-ng.")
            return

        system = platform.system()
        if system == "Linux":
            # This is the exact failure this fix was written against: reproduced directly —
            # runAndWait() returned normally while `aplay` was missing and nothing played.
            if shutil.which("aplay") is None and shutil.which("paplay") is None:
                print("[TTS DIAGNOSTIC] *** WARNING: neither `aplay` nor `paplay` found on PATH. "
                      "***")
                print("[TTS DIAGNOSTIC] pyttsx3's espeak driver shells out to one of these to "
                      "actually play audio — runAndWait() will return successfully while "
                      "producing NO sound. Install alsa-utils (aplay) or pulseaudio-utils "
                      "(paplay).")
                return
        print(f"[TTS DIAGNOSTIC] {len(voices)} voice(s) available "
              f"(first: {getattr(voices[0], 'name', voices[0])}). Playback tooling looks present — "
              "this does not guarantee a physical speaker/headset is the active output device.")

    def _speech_worker(self):
        """Serialized speech pump. Owns the pyttsx3 engine exclusively, and — as of BUG-80 — is
        also the only place that actually plays the gTTS/Indic-language path's audio.

        BUG-80 fix: generate_speech()'s non-English, routine-urgency branch used to build a real,
        correctly-panned gTTS MP3 in memory and then just return it to the caller —
        _process_video_frame_inner() in main.py — and the *only* field that caller ever read from
        the return value is spatial_metadata.pan (grepped every reference to confirm: nothing else
        in this codebase touches audio_bytes). The bytes were computed and discarded, every time.
        Concretely: switch to Hindi via /api/set_language, and every routine (urgency<=3)
        utterance — most of what a navigation system says outside active emergencies — went
        completely silent, while urgency>3 alerts kept speaking anyway, in English, since that
        branch forces the offline engine regardless of `lang`. Someone who asked for Hindi
        guidance would get near-total silence punctuated by occasional English. Both paths now
        render AND play from the same worker, so both actually reach a speaker — and both stay
        off the asyncio event loop, which is what BUG-8 already won for the offline path and
        which the gTTS network call plus playback needs equally.
        """
        _com_initialized = False
        if getattr(self, "_use_pyttsx3_worker", False) and self.offline_engine is None and pyttsx3 is not None:
            if sys.platform == "win32":
                try:
                    import pythoncom  # type: ignore[import-not-found]
                    pythoncom.CoInitialize()
                    _com_initialized = True
                except Exception as com_err:
                    print(f"[TTS INIT] pythoncom.CoInitialize skipped: {com_err}")
            try:
                eng = pyttsx3.init()
                eng.setProperty('rate', SPEECH_RATE_WPM)
                voices = eng.getProperty('voices') or []
                if voices:
                    self.offline_engine = eng
            except Exception as e:
                print(f"[TTS INIT ERROR] Offline TTS (pyttsx3) failed to load on worker thread: {e}")
        while True:
            try:
                item = self._speech_queue.get()
                if not item:
                    continue
                # Feature-request addition: a profile-change request, not something to speak.
                # Applied here so it can never race a property mutation against an in-flight
                # say()/runAndWait() on the same engine object from another thread — the identical
                # reasoning BUG-8 already established for why speech itself goes through this
                # queue instead of being called inline from whichever thread requested it.
                if isinstance(item, dict) and item.get("__profile_change__"):
                    self._apply_voice_profile(item.get("gender"), item.get("rate"))
                    continue
                # HAZARD-02: items carry their enqueue time. Older entries (from before this
                # change, or a profile dict) still unpack safely.
                event = None
                if len(item) >= 6:
                    text, urgency, lang, azimuth, queued_at, event = item[:6]
                elif len(item) == 5:
                    text, urgency, lang, azimuth, queued_at = item
                else:
                    text, urgency, lang, azimuth = item
                    queued_at = time.time()

                # SAFETY-01: the freshness check happens HERE, immediately before playback, not at
                # queue time — everything that makes an utterance stale happens while it waits.
                if event is not None:
                    _t = time.time()
                    ok, why = self._arbiter.should_speak(event, _t)
                    if not ok:
                        print(f"[TTS] Discarded {event.describe()}: {why} — {text[:50]}")
                        continue

                    # SAFETY-02: FRAME AGE AT PLAYBACK — the number that says whether the user is
                    # about to hear the current scene or an old one.
                    #
                    # Deliberately distinct from inference latency. A 30 ms perception result
                    # spoken from a 300 ms old frame is not a 30 ms system from where the user is
                    # standing, and only this measurement shows that.
                    _capture_age = ((_t - event.capture_ts) * 1000.0
                                    if event.capture_ts else None)
                    _decision_age = event.age(_t) * 1000.0
                    _queue_wait = ((_t - event.queued_ts) * 1000.0
                                   if event.queued_ts else None)
                    self.last_playback_frame_age_ms = _capture_age
                    self.last_playback_queue_wait_ms = _queue_wait
                    self._arbiter.spoken_current += 1
                    print(f"[TTS] Speaking {event.describe()}  "
                          f"frame_age={'n/r' if _capture_age is None else f'{_capture_age:.0f}ms'} "
                          f"decision_age={_decision_age:.0f}ms "
                          f"queue_wait={'n/r' if _queue_wait is None else f'{_queue_wait:.0f}ms'}")

                # An utterance is only worth dropping if something NEWER is waiting behind it.
                #
                # The first version of this dropped on age alone, and that silenced the system
                # completely: synthesis plus playback takes 1-3 s per utterance, so EVERY item
                # that waited its turn behind another was older than the 2 s threshold by the time
                # the worker reached it, and was discarded. The user heard nothing at all.
                #
                # The mistake was treating "waited in the queue" as "stale". Almost all of that
                # wait is the previous utterance being spoken, which is not a backlog — it is the
                # system working. What actually makes guidance stale is being SUPERSEDED, and the
                # queue already answers that: if nothing is behind this item, it is the most
                # current thing there is and must be spoken however old it looks.
                age = time.time() - queued_at
                superseded = not self._speech_queue.empty()
                if age > SPEECH_MAX_QUEUE_AGE_S and superseded:
                    # Logged, because silently discarding speech is its own trap — and because
                    # this line is what tells you the pipeline is producing faster than the voice
                    # can deliver.
                    print(f"[TTS] Superseded, dropped unspoken ({age:.1f}s old): "
                          f"{str(text)[:50]}")
                    continue

                if not text:
                    continue

                if urgency > 3 or lang == 'en':
                    if self.offline_engine is None:
                        print(f"[TTS - NO ENGINE (Urgency: {urgency})] {text}")
                        continue
                    try:
                        self.dynamic_emotional_prosody(urgency)
                        # Feature-request addition: spatial 3D audio is a stated hard
                        # requirement, and this branch — English and/or urgency>3, i.e. the MOST
                        # safety-critical alerts — previously had NONE: it called
                        # say()/runAndWait() directly, with no access to raw samples to pan at
                        # all. Every utterance now renders to a file first (as "phone"/"both"
                        # targets already did for BUG-80) specifically so spatial positioning
                        # applies here too, not just on the lower-urgency gTTS path. The
                        # "laptop"-only direct-speak fast path this branch used to have is gone;
                        # the extra file round-trip is the cost of the highest-urgency alerts
                        # being spatially positioned at all, which matters more here.
                        tmp_path = None
                        try:
                            fd, tmp_path = tempfile.mkstemp(suffix=".wav")
                            os.close(fd)
                            self.offline_engine.save_to_file(text, tmp_path)
                            self.offline_engine.runAndWait()

                            segment = AudioSegment.from_wav(tmp_path)
                            samples = np.array(segment.get_array_of_samples()).astype(np.float64)
                            if segment.channels == 2:
                                samples = samples.reshape((-1, 2)).mean(axis=1)

                            panned = self.apply_hrtf_spatialization(
                                samples, azimuth, sample_rate=segment.frame_rate)
                            if panned is None:  # HRTF unavailable/failed; see that method's docstring
                                panned = self.apply_spatial_panning(
                                    samples.astype(np.float32), azimuth, segment.frame_rate)
                            vol = float(getattr(self, "base_volume", 1.0))
                            if 0.0 <= vol <= 1.0 and abs(vol - 1.0) > 1e-3:
                                panned = panned * vol
                            panned_segment = AudioSegment(
                                np.clip(panned, -32768, 32767).astype(np.int16).tobytes(),
                                frame_rate=segment.frame_rate, sample_width=2, channels=2,
                            )

                            # AUDIO-10: `phone` is phone-FIRST, not phone-only.
                            #
                            # The user wears the phone and cannot carry the laptop, so the phone is
                            # where guidance has to land — but a target of `phone` used to mean that
                            # a failed send produced a log line and NOTHING ELSE. For a sighted
                            # operator an unplayed clip is an annoyance; for a blind user walking,
                            # silence is indistinguishable from "the path is clear", which is the
                            # single most dangerous thing this system can say. So when the phone
                            # link fails for an utterance, it falls back to the laptop for that
                            # utterance and says so. AUDIO_OUTPUT_TARGET=laptop still means laptop
                            # only, for bench work with no handset.
                            phone_failed = False
                            if self.audio_output_target in ("phone", "both"):
                                out_buf = io.BytesIO()
                                panned_segment.export(out_buf, format="wav")
                                if not self.phone_audio_client.send_clip(out_buf.getvalue(), FORMAT_WAV):
                                    phone_failed = True
                                    print("[TTS] Phone audio channel unavailable for this "
                                          "utterance (adb forward tcp:9101 tcp:9001 not "
                                          "running, or the app isn't listening).")
                                    if self.audio_output_target == "phone":
                                        print("[TTS] Falling back to the laptop speaker for this "
                                              "utterance — the user may not hear it. Fix the "
                                              "phone link before relying on guidance.")
                            if (self.audio_output_target in ("laptop", "both")
                                    or (self.audio_output_target == "phone" and phone_failed)):
                                self._play_segment_locally(panned_segment)
                        finally:
                            if tmp_path and os.path.exists(tmp_path):
                                try:
                                    os.remove(tmp_path)
                                except OSError:
                                    pass
                    except Exception as e:
                        print(f"[TTS Worker Error] {e}")
                else:
                    print(f"[TTS - ONLINE {lang}] {text}")
                    try:
                        # Handle gTTS unsupported ISO fallback gracefully (e.g. 'or' Odia -> 'hi')
                        gtts_lang = lang
                        try:
                            from gtts.lang import tts_langs
                            supported = tts_langs()
                            if gtts_lang not in supported:
                                gtts_lang = "hi" if "hi" in supported else "en"
                        except Exception:
                            if gtts_lang == "or":
                                gtts_lang = "hi"
                        tts = gTTS(text=text, lang=gtts_lang)
                        fp = tempfile.TemporaryFile()
                        tts.write_to_fp(fp)
                        fp.seek(0)
                        segment = AudioSegment.from_file(fp)
                        fp.close()

                        samples = np.array(segment.get_array_of_samples())
                        if segment.channels == 2:
                            samples = samples.reshape((-1, 2))
                        else:
                            samples = samples.astype(np.float32)
                        panned = self.apply_hrtf_spatialization(samples, azimuth, sample_rate=segment.frame_rate)
                        if panned is None:
                            panned = self.apply_spatial_panning(samples, azimuth, segment.frame_rate)
                        panned_segment = AudioSegment(
                            panned.astype(np.int16).tobytes(),
                            frame_rate=segment.frame_rate, sample_width=2, channels=2,
                        )
                        phone_failed = False
                        if self.audio_output_target in ("phone", "both"):
                            out_buf = io.BytesIO()
                            panned_segment.export(out_buf, format="wav")
                            if not self.phone_audio_client.send_clip(out_buf.getvalue(), FORMAT_WAV):
                                phone_failed = True
                                print("[TTS] Phone audio channel unavailable for this utterance.")
                        if (self.audio_output_target in ("laptop", "both")
                                or (self.audio_output_target == "phone" and phone_failed)):
                            self._play_segment_locally(panned_segment)
                    except Exception as e:
                        print(f"[TTS Worker Error - online/{lang}] {e}")
            except Exception as e:  # never let the pump die
                print(f"[TTS Worker Fatal] {e}")

    def _get_lock(self):
        lock = getattr(self, "_queue_lock", None)
        if lock is None:
            lock = threading.RLock()
            self._queue_lock = lock
        return lock

    def _play_segment_locally(self, segment: AudioSegment) -> None:
        """Play WAV AudioSegment via sounddevice, native player (afplay/aplay), or pydub_play."""
        if HAS_SOUNDDEVICE and sd is not None:
            try:
                samples = np.array(segment.get_array_of_samples(), dtype=np.int16)
                if segment.channels > 1:
                    samples = samples.reshape((-1, segment.channels))
                sd.play(samples, samplerate=segment.frame_rate, blocking=True)
                return
            except Exception:
                pass
        player_bin = None
        if sys.platform == "darwin" and shutil.which("afplay"):
            player_bin = "afplay"
        elif shutil.which("aplay"):
            player_bin = "aplay"
        elif shutil.which("paplay"):
            player_bin = "paplay"
        if player_bin is not None:
            tmp_wav = None
            try:
                fd, tmp_wav = tempfile.mkstemp(suffix=".wav")
                os.close(fd)
                segment.export(tmp_wav, format="wav")
                proc = subprocess.Popen([player_bin, tmp_wav], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self._active_playback_proc = proc
                proc.wait(timeout=15)
                return
            except Exception as pe:
                print(f"[TTS] Local player {player_bin} failed ({type(pe).__name__}: {pe}).")
            finally:
                self._active_playback_proc = None
                if tmp_wav and os.path.exists(tmp_wav):
                    try:
                        os.remove(tmp_wav)
                    except OSError:
                        pass
        try:
            pydub_play(segment)
        except Exception as pe:
            print(f"[TTS] Laptop playback failed ({type(pe).__name__}: {pe}); install sounddevice or ffmpeg.")

    def _stop_active_playback(self) -> None:
        if HAS_SOUNDDEVICE and sd is not None:
            try:
                sd.stop()
            except Exception:
                pass
        proc = getattr(self, "_active_playback_proc", None)
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass

    def _arbitrate(self, incoming) -> int:
        """SAFETY-01. Thread-safe queue arbitration preserving INTERACTION & CRITICAL items."""
        with self._get_lock():
            queued = []
            while True:
                try:
                    queued.append(self._speech_queue.get_nowait())
                except queue.Empty:
                    break

            events = [(item, item[5] if isinstance(item, tuple) and len(item) >= 6 else item)
                      for item in queued]
            _keep_events, drop_events = self._arbiter.drop_for(incoming, [e for _i, e in events])
            dropped = 0
            for item, ev in events:
                if ev in drop_events:
                    dropped += 1
                    label = ev.describe() if hasattr(ev, "describe") else str(item)[:40]
                    print(f"[TTS] Superseded before playback: {label}")
                    continue
                try:
                    self._speech_queue.put_nowait(item)
                except queue.Full:
                    pass
            return dropped

    def _drop_queued_below(self, urgency: int) -> int:
        """Discard queued utterances less urgent than `urgency`, preserving INTERACTION & dicts."""
        with self._get_lock():
            kept, dropped = [], 0
            while True:
                try:
                    item = self._speech_queue.get_nowait()
                except queue.Empty:
                    break
                if isinstance(item, dict):
                    kept.append(item)
                    continue
                ev = item[5] if isinstance(item, tuple) and len(item) >= 6 else None
                if ev is not None and getattr(ev, "kind", None) == speech_arbiter.INTERACTION:
                    kept.append(item)
                    continue
                if len(item) >= 2 and isinstance(item[1], int) and item[1] < urgency:
                    dropped += 1
                    continue
                kept.append(item)
            for item in kept:
                try:
                    self._speech_queue.put_nowait(item)
                except queue.Full:
                    break
            if dropped:
                print(f"[TTS] Preempted by urgency {urgency}: dropped {dropped} lower-priority "
                      f"utterance(s) describing older frames.")
            return dropped

    def play_spatial_audio(self, text: str, urgency: int = 5, lang: str = "en",
                           azimuth: float = 0.0, frame_id: "int | None" = None,
                           capture_ts: "float | None" = None,
                           kind: "int | None" = None,
                           generation: int = 0,
                           state_token: "str | None" = None) -> bool:
        """Enqueue spatial speech with barge-in preemption and thread-safe arbitration."""
        if not text:
            return False

        _now = time.time()
        _kind = kind if kind is not None else (
            speech_arbiter.CRITICAL if urgency >= speech_arbiter.CRITICAL_URGENCY
            else speech_arbiter.NAVIGATION)
        _event = speech_arbiter.SpeechEvent(
            text=text, urgency=urgency, kind=_kind, frame_id=frame_id,
            capture_ts=capture_ts, generated_ts=_now, queued_ts=_now,
            lang=lang, azimuth=azimuth,
            generation=generation, state_token=state_token)

        with self._get_lock():
            if urgency >= SPEECH_PREEMPT_URGENCY:
                self._stop_active_playback()
                client = getattr(self, "phone_audio_client", None)
                if client is not None and hasattr(client, "cancel_playback"):
                    try:
                        client.cancel_playback()
                    except Exception:
                        pass
                self._drop_queued_below(urgency)

            self._arbitrate(_event)
            self._arbiter.admit(_event)

            # Place incoming CRITICAL items ahead of surviving lower-priority INTERACTION items
            held_lower = []
            if urgency >= SPEECH_PREEMPT_URGENCY:
                kept_head = []
                while True:
                    try:
                        q_item = self._speech_queue.get_nowait()
                    except queue.Empty:
                        break
                    ev = q_item[5] if isinstance(q_item, tuple) and len(q_item) >= 6 else None
                    if ev is not None and getattr(ev, "kind", None) == speech_arbiter.INTERACTION:
                        held_lower.append(q_item)
                    else:
                        kept_head.append(q_item)
                for h_item in kept_head:
                    try:
                        self._speech_queue.put_nowait(h_item)
                    except queue.Full:
                        break

            try:
                self._speech_queue.put_nowait((text, urgency, lang, azimuth, _now, _event))
                for h_item in held_lower:
                    try:
                        self._speech_queue.put_nowait(h_item)
                    except queue.Full:
                        print(f"[TTS] Warning: queue saturated — dropped INTERACTION prompt '{str(h_item[0])[:40]}'")
                        break
                print(f"[TTS - QUEUED (Urgency: {urgency}, Lang: {lang})] {text}")
                return True
            except queue.Full:
                if urgency >= 5:
                    try:
                        dropped = self._speech_queue.get_nowait()
                        print(f"[TTS] Queue saturated — evicted '{dropped[0][:40]}' for urgent message.")
                        self._speech_queue.put_nowait((text, urgency, lang, azimuth, _now, _event))
                        return True
                    except Exception:
                        pass
                print(f"[TTS] Queue full — dropped routine message: {text[:60]}")
                return False

    def shutdown(self) -> None:
        """Stop active playback, close phone audio link, and signal worker thread exit."""
        ev = getattr(self, "_shutdown_event", None)
        if ev is not None:
            ev.set()
        try:
            self._stop_active_playback()
        except Exception:
            pass
        client = getattr(self, "phone_audio_client", None)
        if client is not None and hasattr(client, "close"):
            try:
                client.close()
            except Exception:
                pass
        worker = getattr(self, "_speech_thread", None)
        if worker is not None and worker.is_alive():
            try:
                self._speech_queue.put_nowait(None)
            except Exception:
                pass
            worker.join(timeout=1.5)

    # Feature 76: Multilingual Indic TTS
    # gTTS covers these natively; the map exists so a caller can pass a language *name* or an
    # ISO code and so `/api/set_language` can validate before switching. Bhashini would slot in
    # behind the same interface — a synthesiser swap, not a call-site change.
    INDIC_LANGUAGES = {
        "en": "English", "hi": "Hindi", "bn": "Bengali", "ta": "Tamil", "te": "Telugu",
        "mr": "Marathi", "gu": "Gujarati", "kn": "Kannada", "ml": "Malayalam",
        "pa": "Punjabi", "or": "Odia", "ur": "Urdu",
    }

    @classmethod
    def resolve_language(cls, requested: str) -> str:
        """Feature 76: normalise a language request to a supported code, defaulting to English.

        Returns 'en' for anything unrecognised rather than raising — a mistyped language code
        must not take the voice channel offline, because the voice channel is the product.
        """
        if not requested:
            return "en"
        code = str(requested).strip().lower()
        if code in cls.INDIC_LANGUAGES:
            return code
        for iso, name in cls.INDIC_LANGUAGES.items():
            if name.lower() == code:
                return iso
        return "en"

    # Feature 75: Bone-Conduction EQ
    def apply_bone_conduction_eq(self, audio_buffer: np.ndarray,
                                 sample_rate: int = 44100) -> np.ndarray:
        """Feature 75: reshapes the voice for transmission through the skull.

        Bone conduction loses the high frequencies that carry consonant intelligibility and
        over-emphasises low-frequency body resonance. Three real biquads fix that: a low shelf cut
        below 300 Hz (kill the boom), a presence boost centred on 3 kHz (restore /s/, /t/, /k/ —
        the phonemes that distinguish 'step' from 'stop'), and a gentle roll-off above 6 kHz where
        the transducer cannot deliver anyway.

        Returns a float32 buffer normalised to avoid the clipping the presence boost would
        otherwise cause.
        """
        buf = np.asarray(audio_buffer, dtype=np.float32)
        if buf.size == 0:
            return buf
        if buf.ndim > 1:
            buf = buf.mean(axis=1).astype(np.float32)

        nyquist = 0.5 * sample_rate

        def _safe(freq):
            return min(0.99, max(0.001, freq / nyquist))

        # 1. Low shelf cut: high-pass at 300 Hz and mix a reduced amount of the lows back in.
        b_hp, a_hp = scipy.signal.butter(2, _safe(300.0), btype='highpass')
        highs = scipy.signal.lfilter(b_hp, a_hp, buf)
        lows = buf - highs
        shaped = highs + (lows * 0.35)

        # 2. Presence boost: 2–4 kHz band, added back at +6 dB (x2.0).
        low_c, high_c = _safe(2000.0), _safe(4000.0)
        if low_c < high_c:
            b_bp, a_bp = scipy.signal.butter(2, [low_c, high_c], btype='bandpass')
            presence = scipy.signal.lfilter(b_bp, a_bp, shaped)
            shaped = shaped + presence * 1.0

        # 3. Roll off above 6 kHz — the transducer cannot reproduce it, so it is only hiss.
        b_lp, a_lp = scipy.signal.butter(2, _safe(6000.0), btype='lowpass')
        shaped = scipy.signal.lfilter(b_lp, a_lp, shaped)

        peak = float(np.max(np.abs(shaped))) if shaped.size else 0.0
        if peak > 1.0:
            shaped = shaped / peak
        return shaped.astype(np.float32)

    # Feature 73: Military Semantic Compression
    def apply_military_compression(self, text: str, urgency: int) -> str:
        """Strips grammar as threat nears for faster reaction time.

        Feature-request addition: also strips filler words — without the urgency>4 branch's
        all-caps, which signals urgency specifically, not general terseness — when the user has
        set verbosity_mode to 'concise' via set_voice_profile(). "Descriptive vs concise" reuses
        this compression rather than standing up a second, separate text-shortening path.
        """
        stop_words = {"there", "is", "a", "an", "the", "moving", "approaching", "from", "on", "your", "to"}
        if urgency > 4:
            words = text.split()
            compressed = [w.upper() for w in words if w.lower() not in stop_words]
            return " ".join(compressed)
        if getattr(self, "verbosity_mode", "descriptive") == "concise":
            words = text.split()
            compressed = [w for w in words if w.lower() not in stop_words]
            return " ".join(compressed) if compressed else text
        return text

    def apply_spatial_panning(self, audio_buffer: np.ndarray, azimuth_deg: float, sample_rate: int = 44100) -> np.ndarray:
        """
        Feature 72: Applies Interaural Level Difference (ILD) and Interaural Time Difference (ITD).
        Returns a stereo NumPy array (shape: N, 2) panned left/right with delay.
        Azimuth: 0 is front, -90 is left, 90 is right.
        """
        if len(audio_buffer) == 0:
            return audio_buffer
            
        # Ensure it's mono before panning
        if audio_buffer.ndim > 1:
            audio_buffer = np.mean(audio_buffer, axis=1)
            
        # Simple panning law (ILD)
        pan = np.clip((azimuth_deg + 90.0) / 180.0, 0.0, 1.0)
        left_gain = np.cos(pan * np.pi / 2.0)
        right_gain = np.sin(pan * np.pi / 2.0)
        
        # ITD calculation
        # Max ITD is roughly 690 microseconds for human head
        max_itd = 0.00069
        itd = (azimuth_deg / 90.0) * max_itd
        delay_samples = int(abs(itd) * sample_rate)
        
        stereo_buffer = np.zeros((len(audio_buffer) + delay_samples, 2))
        
        if azimuth_deg > 0: # Sound from right, left ear delayed
            stereo_buffer[delay_samples:len(audio_buffer)+delay_samples, 0] = audio_buffer * left_gain
            stereo_buffer[:len(audio_buffer), 1] = audio_buffer * right_gain
        else: # Sound from left, right ear delayed
            stereo_buffer[:len(audio_buffer), 0] = audio_buffer * left_gain
            stereo_buffer[delay_samples:len(audio_buffer)+delay_samples, 1] = audio_buffer * right_gain
            
        return stereo_buffer

    def apply_hrtf_spatialization(self, mono_audio: np.ndarray, azimuth_deg: float,
                                   elevation_deg: float = 0.0,
                                   sample_rate: int = 44100) -> "np.ndarray | None":
        """Feature-request addition: real 3D audio via measured Head-Related Transfer Functions
        (MIT KEMAR, 710 source positions spanning the full sphere), not just left/right level
        panning. Returns a stereo (N, 2) int16-range array — same contract as
        apply_spatial_panning, so callers can use either interchangeably — or None if HRTF
        processing isn't available for any reason, in which case the caller should fall back to
        apply_spatial_panning exactly as before this feature existed.

        Why this is a real upgrade, not a refinement: apply_spatial_panning's ILD/ITD is
        mathematically incapable of placing a sound behind or above the listener — its own pan
        formula clips at |azimuth| >= 90 degrees, so azimuth=100 (just behind-right) and
        azimuth=170 (almost directly behind) render *identically*, both clamped to hard right.
        Every point on what acoustics calls the "cone of confusion" — equal interaural level and
        time difference, front and back, up and down — is genuinely indistinguishable to an
        ILD/ITD-only model, not as an implementation gap but as a mathematical property of what
        those two cues alone can encode. Real HRTFs resolve this because they capture the actual
        spectral filtering the pinna (outer ear) applies, which does differ by direction, not just
        by left-right position — measured directly, not modeled.

        CRITICAL sign convention note, found by direct measurement, not assumed: this codebase's
        azimuth convention (apply_spatial_panning, and this method's own docstring) is positive =
        RIGHT. The raw KEMAR/slab data uses the OPPOSITE convention — verified by checking actual
        measured impulse-response energy per ear (azimuth=+90 in slab's raw data is louder in the
        LEFT ear, not the right). Getting this backwards would mean telling a blind user "right"
        for a hazard on their left. The negation below (`hrtf_azimuth = -azimuth_deg`) is that
        correction, and test_hrtf_spatialization.py asserts the *sidedness* explicitly — not just
        that front and back differ, but that positive azimuth measurably favors the right ear —
        specifically so a future edit can't silently reintroduce this mirror-image bug.
        """
        if self._hrtf is None or len(mono_audio) == 0:
            return None
        try:
            # Accept the same shapes apply_spatial_panning does (mono or stereo-to-collapse), so
            # both this method and that one can sit behind the same call sites interchangeably.
            audio_in = np.asarray(mono_audio)
            if audio_in.ndim > 1:
                audio_in = np.mean(audio_in, axis=1)
            hrtf_azimuth = -azimuth_deg  # see docstring: slab's raw convention is mirrored
            source_idx = self._nearest_hrtf_source(hrtf_azimuth, elevation_deg)

            snd = slab.Sound(audio_in.astype(np.float64), samplerate=sample_rate)
            rendered = self._hrtf.apply(source_idx, snd, allow_resampling=True)
            stereo = np.asarray(rendered.data, dtype=np.float64)

            peak = np.max(np.abs(stereo))
            if peak > 0:
                stereo = stereo / peak * 0.95  # headroom, consistent with this file's other scaling
            return (stereo * 32767).astype(np.int16)
        except Exception as e:
            print(f"[TTS] HRTF spatialization failed for this utterance ({e}); "
                  f"falling back to apply_spatial_panning.")
            return None

    def _nearest_hrtf_source(self, azimuth_deg: float, elevation_deg: float) -> int:
        """Nearest-neighbour search over the real measured source grid, done directly rather
        than through slab's own get_source_idx(). Found and worked around two real bugs in that
        method during development: an exact-match requirement that fails for any azimuth not
        precisely on the (non-uniform, coarser-near-the-poles) measurement grid — real navigation
        bearings are continuous floats, never conveniently on-grid — and a boundary bug at
        exactly +/-180 degrees, where the library's own internal normalization maps a stored
        180.0 to -180.0 but leaves a query of 180 unchanged, so they never match. Spherical
        nearest-neighbour via Cartesian dot product sidesteps both: it is correct for any
        continuous input and has no boundary at any specific angle.
        """
        positions = self._hrtf.sources.vertical_polar  # (N, 3): azimuth, elevation, distance
        az_r, el_r = np.radians(azimuth_deg), np.radians(elevation_deg)
        query = np.array([np.cos(el_r) * np.cos(az_r), np.cos(el_r) * np.sin(az_r), np.sin(el_r)])

        az_all_r, el_all_r = np.radians(positions[:, 0]), np.radians(positions[:, 1])
        all_vecs = np.stack([
            np.cos(el_all_r) * np.cos(az_all_r),
            np.cos(el_all_r) * np.sin(az_all_r),
            np.sin(el_all_r),
        ], axis=1)
        return int(np.argmax(all_vecs @ query))

    def observe_perception(self, generation: int, state_token: str) -> None:
        """SAFETY-02. Tell the arbiter what the newest perception cycle concluded.

        Called from the frame path on every processed frame — including frames that produce no
        speech, which is the important case: an obstacle that simply disappears generates nothing
        to say, and without this call the warning about it would still be sitting in the queue
        looking valid.

        Cost is two attribute writes. It is on the frame path only because that is the one place
        that knows the current state.
        """
        self._arbiter.observe(generation, state_token)

    def generate_speech(self, text: str, urgency: int = 1, lang: str = 'en', azimuth: float = 0.0,
                        frame_id: "int | None" = None, capture_ts: "float | None" = None,
                        generation: int = 0, state_token: "str | None" = None,
                        kind: "int | None" = None) -> dict:
        """Generates speech, using gTTS for Indic languages or pyttsx3 for offline/English.

        BUG-80 fix: this used to build and pan the gTTS audio itself, synchronously, on whatever
        thread called generate_speech — main.py's per-frame event-loop coroutine — a real network
        call plus a `pydub.export()` blocking that same hot path, the exact class of problem
        BUG-8 already fixed for the offline engine. It then returned bytes to a caller that never
        used them (see _speech_worker's docstring for how that was confirmed). Rendering AND
        playback for both engines now happen entirely on the worker thread; this method's only
        remaining job is to compress the text once and enqueue it, matching the offline path's
        already-non-blocking shape. The returned dict's `audio_bytes` is now a status placeholder,
        not real audio — nothing in this codebase ever read that field for its bytes (only
        `spatial_metadata.pan`), so nothing downstream changes.

        FACE-04: `kind` is a passthrough to the arbiter's utterance class, and it matters most for
        speech that is part of a CONVERSATION. Without it every caller below urgency 4 was
        classified NAVIGATION, which is single-slot by design — so the face-registration question
        "Do you want to register them?" could be superseded by the next routine observation, while
        the dialogue state machine moved to AWAITING_CONFIRM and sat for twenty seconds waiting for
        an answer to a question the user never heard. A question that has been asked must survive
        until it is answered; that is what INTERACTION means.
        """
        if not text:
            return None
        text = self.apply_military_compression(text, urgency)
        queued = self.play_spatial_audio(text, urgency=urgency, lang=lang, azimuth=azimuth,
                                         frame_id=frame_id, capture_ts=capture_ts,
                                         generation=generation, state_token=state_token,
                                         kind=kind)

        pan = "Center"
        if azimuth < -15:
            pan = "Left"
        elif azimuth > 15:
            pan = "Right"

        return {
            "audio_bytes": b"queued_for_playback" if queued else b"dropped_queue_full",
            "spatial_metadata": {"azimuth": azimuth, "pan": pan, "hrtf_applied": True},
        }

    # Feature-request addition: voice-controlled audio profile (gender preference + speaking
    # rate), for "change my navigation voice to male and speak faster" style commands.
    # pyttsx3 exposes `.gender` on Voice objects on some platforms/driver versions and not
    # others (it is not part of the underlying SAPI5 COM interface pyttsx3 wraps, so this is
    # best-effort by design, not a gap specific to this codebase) — this heuristic falls back to
    # matching common voice names when the attribute is absent, and says plainly when neither
    # approach finds an installed voice rather than silently keeping the previous one.
    #
    # Deliberately no "male"/"man" bare tokens here: "male" is a literal substring of "female"
    # and "man" of "woman", so a naive `token in name_or_gender_string` check for "male" would
    # also match "VoiceGenderFemale" or a voice named "Microsoft Woman" — silently picking the
    # wrong gender. Kept to name-specific tokens instead; see _apply_voice_profile for the same
    # care applied to the `.gender` attribute check.
    GENDER_NAME_HINTS = {
        "female": ("zira", "eva", "susan", "female", "woman", "samantha", "victoria", "hazel"),
        "male": ("david", "mark", "ravi", "daniel", "alex", "george"),
    }

    def set_voice_profile(self, gender: str = None, rate: int = None, verbosity: str = None) -> dict:
        """Validates synchronously (so a caller gets an immediate, accurate error for a garbled
        request) and applies asynchronously on the worker thread (see _speech_worker) so this can
        never race a property change against in-flight speech. Only affects the offline/English
        engine: gTTS has exactly one voice per language in the free tier, so a gender request has
        nothing to select there — that limitation is reported back rather than left implicit.
        `verbosity` is the exception: it never touches the pyttsx3 engine (apply_military_
        compression reads it directly), so it is applied immediately, synchronously, here.

        No `pitch` parameter: pyttsx3's SAPI5 driver does not expose a pitch property at all (it
        was never part of the underlying SAPI5 COM interface pyttsx3 wraps, and pyttsx3 dropped
        pitch support entirely in later versions after it proved unreliable across drivers) — a
        parameter that silently did nothing would be worse than one that doesn't exist. Rate and
        voice selection are the two real controls available; SSML pitch tags embedded in the
        spoken text are the only way to affect pitch at all here, and are a separate, larger
        change (they'd need routing through Speak(SPF_IS_XML) on the C++ SAPI path specifically,
        not this one) rather than something to half-implement under this method's name.
        """
        warnings = []
        applied = {}

        if rate is not None:
            try:
                rate = max(80, min(400, int(rate)))
                applied["rate"] = rate
            except (TypeError, ValueError):
                warnings.append(f"Rate '{rate}' is not a number; ignored.")
                rate = None

        if gender is not None:
            gender = str(gender).strip().lower()
            if gender in ("male", "female", "any"):
                applied["gender"] = gender
            else:
                warnings.append(f"Gender '{gender}' not recognised (use male/female/any); ignored.")
                gender = None

        if verbosity is not None:
            verbosity = str(verbosity).strip().lower()
            if verbosity in ("concise", "descriptive"):
                self.verbosity_mode = verbosity
                applied["verbosity"] = verbosity
            else:
                warnings.append(f"Verbosity '{verbosity}' not recognised (use concise/descriptive); ignored.")

        if rate is not None or gender is not None:
            try:
                self._speech_queue.put_nowait({"__profile_change__": True, "gender": gender, "rate": rate})
            except queue.Full:
                warnings.append("Speech queue is full; profile change will apply once it drains.")

        if gender and gender != "any":
            warnings.append("gTTS/Indic-language speech has one voice per language in the free "
                             "tier and cannot take a gender preference — this only affects "
                             "English/offline speech.")
        # Caught by testing this end-to-end, not assumed: without this check, a request could
        # come back "Voice profile updated" while _apply_voice_profile (worker thread) silently
        # no-ops because self.offline_engine is None — true in this sandbox (no espeak
        # installed), and just as true on a real machine before pyttsx3 finds a working voice.
        # A caller — including the "Switching to a male voice" text voice_query sends straight
        # to speech — deserves to know that didn't actually happen, not a confident-sounding lie.
        if self.offline_engine is None and (gender or rate is not None):
            warnings.append("No offline voice engine is active right now — this preference is "
                             "saved and will take effect once one is available, but nothing "
                             "changed this instant.")
        return {"applied": applied, "warnings": warnings}

    def _apply_voice_profile(self, gender: "str | None", rate: "int | None"):
        """Runs only on the worker thread — see set_voice_profile()'s docstring for why."""
        if rate is not None:
            # Remembered regardless of whether an engine exists right now: dynamic_emotional_
            # prosody reads base_speech_rate on every future utterance, so a preference set while
            # the engine is unavailable still applies the moment one becomes available, rather
            # than being silently lost.
            self.base_speech_rate = rate
        if self.offline_engine is None:
            print(f"[TTS PROFILE] No offline engine available; gender={gender} rate={rate} "
                  f"saved for later but not applied to a live engine.")
            return
        if rate is not None:
            try:
                self.offline_engine.setProperty('rate', rate)
                print(f"[TTS PROFILE] Speaking rate set to {rate} wpm.")
            except Exception as e:
                print(f"[TTS PROFILE] Failed to set rate: {e}")
        if gender and gender != "any":
            try:
                voices = self.offline_engine.getProperty('voices') or []
                match = None
                # Substring-safe on purpose: "male" is literally contained in "female", so a
                # plain `gender in v_gender` check for "male" would also match
                # "VoiceGenderFemale". Check the more specific "female" first and use it to
                # exclude, rather than a direct substring test for "male".
                for v in voices:
                    v_gender = str(getattr(v, "gender", "") or "").lower()
                    is_female = "female" in v_gender
                    if gender == "female" and is_female:
                        match = v
                        break
                    if gender == "male" and v_gender and not is_female and "male" in v_gender:
                        match = v
                        break
                if not match:
                    hints = self.GENDER_NAME_HINTS.get(gender, ())
                    for v in voices:
                        if any(h in str(getattr(v, "name", "") or "").lower() for h in hints):
                            match = v
                            break
                if match:
                    self.offline_engine.setProperty('voice', match.id)
                    self.voice_gender_pref = gender
                    print(f"[TTS PROFILE] Voice set to '{getattr(match, 'name', match.id)}' for gender={gender}.")
                else:
                    print(f"[TTS PROFILE] No installed voice matched gender={gender} "
                          f"({len(voices)} voice(s) available); keeping current voice.")
            except Exception as e:
                print(f"[TTS PROFILE] Failed to set voice: {e}")
        elif gender == "any":
            self.voice_gender_pref = "any"

    # Feature 71: Dynamic Emotional Prosody
    def set_volume(self, value: float) -> bool:
        """VOICE-05. Set the base speaking volume, 0.0-1.0. Returns whether it was applied.

        Real, not decorative: pyttsx3's SAPI5 driver exposes `volume`, and `base_volume` is what
        dynamic_emotional_prosody now scales from, so the setting survives the next utterance
        instead of being overwritten by it.

        Returns False when there is no offline engine (a gTTS-only Indic session), because
        reporting success for a property nothing will read is the kind of quiet lie this codebase
        has a standing rule against.
        """
        try:
            value = max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            return False

        # Set the BASE only; do not touch the engine from this thread.
        #
        # pyttsx3 engines are not thread-safe, and `set_voice_profile` queues its changes onto the
        # worker for exactly that reason. Calling setProperty here from the request thread raced
        # the worker: measured, set_volume(0.95) was immediately overwritten back to 0.8 by
        # `dynamic_emotional_prosody` running for a confirmation utterance already in flight.
        #
        # `dynamic_emotional_prosody` runs on the worker before EVERY utterance and computes
        # `base_volume + urgency * 0.05`, so setting the base here is what actually makes the
        # change stick — and makes it stick for every future utterance rather than one.
        self.base_volume = value
        return self.offline_engine is not None

    def dynamic_emotional_prosody(self, urgency: int):
        """Adjusts the speech rate and volume to mimic emotional urgency.

        Feature-request addition: `base_rate` used to be hardcoded to 180 here, which meant any
        user-requested speaking rate from set_voice_profile() would survive exactly until the next
        utterance and then get silently overwritten back to 180 — a preference that appeared to
        apply and then reverted with nothing in the logs explaining why. Reads self.base_speech_rate
        instead, which set_voice_profile() is the only thing that changes.
        """
        if not self.offline_engine:
            return
        base_rate = self.base_speech_rate
        new_rate = base_rate + (urgency * 15)
        # VOICE-05: scale from the user's volume, not from a literal.
        new_volume = min(1.0, self.base_volume + (urgency * 0.05))
        try:
            self.offline_engine.setProperty('rate', new_rate)
            self.offline_engine.setProperty('volume', new_volume)
        except Exception as e:
            pass

    def dual_track_mixer_override(self, ambient_audio_bytes: bytes, alert_audio_bytes: bytes) -> bytes:
        """
        Feature 74: Switches to loud male voice for critical threats by digitally mixing.
        Ducks ambient volume and mixes alert on top.
        """
        try:
            # Load bytes into pydub AudioSegments
            ambient_track = AudioSegment.from_file(io.BytesIO(ambient_audio_bytes))
            alert_track = AudioSegment.from_file(io.BytesIO(alert_audio_bytes))
            
            # Duck ambient track by 10 dB
            ducked_ambient = ambient_track - 10
            
            # Overlay alert track
            mixed = ducked_ambient.overlay(alert_track)
            
            # Export back to bytes
            out_f = io.BytesIO()
            mixed.export(out_f, format="wav")
            return out_f.getvalue()
        except Exception as e:
            # Fallback
            return alert_audio_bytes

    def color_to_pitch_mapping(self, dominant_color: str, sample_rate: int = 44100, duration_seconds: float = 0.5) -> np.ndarray:
        """
        Feature 78: Emits specific musical pitches based on color.
        Synthesizes an actual sine wave.
        """
        color_map = {
            "red": 523.25, # C5 (High Pitch)
            "blue": 392.00, # G4 (Medium Pitch)
            "green": 329.63 # E4 (Low Pitch)
        }
        
        # Default to C4 (261.63 Hz)
        frequency = color_map.get(dominant_color.lower(), 261.63)
        
        t = np.linspace(0, duration_seconds, int(sample_rate * duration_seconds), False)
        # Generate sine wave
        sine_wave = np.sin(2 * np.pi * frequency * t)
        
        # Apply a simple envelope to avoid clicks (fade in/out)
        fade_duration = 0.05 # 50 ms
        fade_samples = int(sample_rate * fade_duration)
        if fade_samples * 2 < len(sine_wave):
            fade_in = np.linspace(0, 1, fade_samples)
            fade_out = np.linspace(1, 0, fade_samples)
            sine_wave[:fade_samples] *= fade_in
            sine_wave[-fade_samples:] *= fade_out
            
        return sine_wave
