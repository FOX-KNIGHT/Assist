pluginManagement {
    val flutterSdkPath =
        run {
            val properties = java.util.Properties()
            file("local.properties").inputStream().use { properties.load(it) }
            val flutterSdkPath = properties.getProperty("flutter.sdk")
            require(flutterSdkPath != null) { "flutter.sdk not set in local.properties" }
            flutterSdkPath
        }

    includeBuild("$flutterSdkPath/packages/flutter_tools/gradle")

    repositories {
        google()
        mavenCentral()
        gradlePluginPortal()
    }

    // maplibre_android 0.3.6 applies `org.jlleitschuh.gradle.ktlint` in its own build.gradle.kts
    // with NO version, which Gradle cannot resolve from a plugin repository — the build fails
    // before compiling a line of our code:
    //
    //   Plugin [id: 'org.jlleitschuh.gradle.ktlint'] was not found in any of the following
    //   sources ... (plugin dependency must include a version number for this source)
    //
    // It is a packaging defect in that package, not something wrong here. Supplying the version
    // from our side fixes it without patching the pub cache, which would be machine-local and
    // silently lost the next time the cache is cleaned. Only the plugin's VERSION is pinned; it
    // is a lint plugin for that package's own sources and does nothing to ours.
    resolutionStrategy {
        eachPlugin {
            if (requested.id.id == "org.jlleitschuh.gradle.ktlint") {
                useVersion("12.1.1")
            }
        }
    }
}

plugins {
    id("dev.flutter.flutter-plugin-loader") version "1.0.0"
    id("com.android.application") version "9.0.1" apply false
    id("org.jetbrains.kotlin.android") version "2.3.20" apply false
}

include(":app")
