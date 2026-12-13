plugins {
    id("com.android.application")
    // The Flutter Gradle Plugin must be applied after the Android and Kotlin Gradle plugins.
    id("dev.flutter.flutter-gradle-plugin")
}

android {
    namespace = "com.blindnav.guardian_admin"
    compileSdk = flutter.compileSdkVersion
    ndkVersion = flutter.ndkVersion

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    defaultConfig {
        // TODO: Specify your own unique Application ID (https://developer.android.com/studio/build/application-id.html).
        applicationId = "com.blindnav.guardian_admin"
        // You can update the following values to match your application needs.
        // For more information, see: https://flutter.dev/to/review-gradle-config.
        minSdk = flutter.minSdkVersion
        targetSdk = flutter.targetSdkVersion
        versionCode = flutter.versionCode
        versionName = flutter.versionName
    }

    buildTypes {
        release {
            // TODO: Add your own signing config for the release build.
            // Signing with the debug keys for now, so `flutter run --release` works.
            signingConfig = signingConfigs.getByName("debug")

            // R8 IS OFF FOR THIS APP, DELIBERATELY, AND TURNING IT BACK ON BREAKS THE MAP.
            //
            // With minification enabled, the release APK installs and runs, the telemetry link
            // connects, the panel populates — and the map is a black rectangle. The only sign is
            // in logcat, on the phone, at the moment the map screen is built:
            //
            //   E MethodChannel#flutter/platform_views: Failed to handle method call
            //   E MethodChannel#flutter/platform_views: java.lang.NullPointerException
            //       at io.flutter.plugin.platform.j.d(r8-map-id-934adf...:54)
            //   E flutter : Unhandled Exception: PlatformException(error, null, null, ...)
            //
            // MapLibre renders through an Android platform view, and R8 rewrites enough of that
            // path that its creation NPEs. Verified by bisecting on build type alone: the same
            // commit, same device (Galaxy S23 FE), same engine — `--debug` renders the map, 3D
            // buildings, marker and trail with zero exceptions; `--release` with R8 renders black
            // every time.
            //
            // Two things make this worth a hard switch-off rather than a keep-rule hunt. It fails
            // SILENTLY: nothing in the UI says the map died, so a release build looks like a
            // working app with an unlucky blank area, and the failure cannot be reproduced in
            // debug at all. And this is a caregiver's monitoring tool — the map is the product;
            // an APK that ships without it is worse than a slightly larger download.
            //
            // Cost, stated plainly: a bigger APK and no obfuscation. There is nothing secret in
            // this app — it is a read-only viewer whose one credential is typed in by the user
            // and kept in SharedPreferences — so obfuscation was buying very little here.
            isMinifyEnabled = false
            isShrinkResources = false
        }
    }
}

kotlin {
    compilerOptions {
        jvmTarget = org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17
    }
}

flutter {
    source = "../.."
}
