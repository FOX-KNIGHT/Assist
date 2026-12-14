package android.os

/** Compile-time-only stub — see Log.kt's docstring for what this does and does not prove. */
object SystemClock {
    @JvmStatic fun elapsedRealtime(): Long = System.nanoTime() / 1_000_000
}
