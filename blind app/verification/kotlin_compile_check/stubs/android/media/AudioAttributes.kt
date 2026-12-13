package android.media

/** Compile-time-only stub — see Log.kt's docstring for what this does and does not prove. */
class AudioAttributes private constructor() {
    companion object {
        const val USAGE_ASSISTANCE_NAVIGATION_GUIDANCE = 12
        const val CONTENT_TYPE_SPEECH = 1
    }

    class Builder {
        fun setUsage(usage: Int): Builder = this
        fun setContentType(contentType: Int): Builder = this
        fun build(): AudioAttributes = AudioAttributes()
    }
}
