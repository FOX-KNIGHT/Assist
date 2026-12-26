# Flutter embedding & platform view reflection rules (MapLibre Android PlatformView)
-keep class io.flutter.plugin.platform.** { *; }
-keep class io.flutter.embedding.** { *; }
-keep class io.flutter.view.** { *; }
-keep class com.blindnav.guardian_admin.** { *; }

# MapLibre Native / Android bindings & JNI callbacks
-keep class org.maplibre.** { *; }
-dontwarn org.maplibre.**
-keepclassmembers class * {
    @androidx.annotation.Keep *;
}

# Flutter embedding optional deferred-components Play Core references
-dontwarn com.google.android.play.core.splitcompat.SplitCompatApplication
-dontwarn com.google.android.play.core.splitinstall.**
-dontwarn com.google.android.play.core.tasks.**
