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
