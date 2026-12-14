package android.content

import java.io.File

/** Compile-time-only stub — see Log.kt's docstring for what this does and does not prove. */
open class Context {
    open val cacheDir: File = File(System.getProperty("java.io.tmpdir") ?: "/tmp")
}
