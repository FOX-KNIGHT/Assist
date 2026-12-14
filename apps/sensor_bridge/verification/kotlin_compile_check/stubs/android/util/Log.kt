package android.util

/**
 * Compile-time-only stub. NOT the real android.util.Log — this sandbox has no Android SDK
 * (dl.google.com and the Android Gradle Plugin's dependencies are not on the network allowlist
 * that made even a plain, non-Android kotlinc reachable via GitHub releases). Signatures match
 * the real android.util.Log exactly for the overloads this codebase actually calls, so a real
 * Kotlin compiler can type-check against them — this proves the code is syntactically and
 * type-correct, nothing more. It does not, and cannot, prove the code behaves correctly on a
 * real device; only real hardware can do that.
 */
object Log {
    @JvmStatic fun i(tag: String, msg: String): Int = 0
    @JvmStatic fun w(tag: String, msg: String): Int = 0
    @JvmStatic fun w(tag: String, msg: String, tr: Throwable): Int = 0
    @JvmStatic fun e(tag: String, msg: String): Int = 0
    @JvmStatic fun e(tag: String, msg: String, tr: Throwable): Int = 0
}
