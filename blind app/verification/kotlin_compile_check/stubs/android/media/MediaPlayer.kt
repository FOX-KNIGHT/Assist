package android.media

/** Compile-time-only stub — see Log.kt's docstring for what this does and does not prove. */
class MediaPlayer {
    fun interface OnCompletionListener {
        fun onCompletion(mp: MediaPlayer)
    }

    fun interface OnErrorListener {
        fun onError(mp: MediaPlayer, what: Int, extra: Int): Boolean
    }

    var isPlaying: Boolean = false
        private set

    fun setAudioAttributes(attributes: AudioAttributes) {}
    fun setDataSource(path: String) {}
    fun setOnCompletionListener(listener: OnCompletionListener?) {}
    fun setOnErrorListener(listener: OnErrorListener?) {}
    fun prepare() {}
    fun start() { isPlaying = true }
    fun stop() { isPlaying = false }
    fun release() {}
}
