import 'package:flutter/material.dart';

/// Rin design tokens (from the Rin UI designs): warm almond canvas, white hairline cards, Japanese maple red,
/// charcoal ink; Space Grotesk for display, Hanken Grotesk for text. Light is the reference; dark mirrors it.
class Brand {
  static const maple = Color(0xFFC83228);
  static const mapleHover = Color(0xFFA51613);
  static const mapleSoft = Color(0xFFFDF1F0);
  static const background = Color(0xFFFAF7F2);
  static const surface = Color(0xFFFFFFFF);
  static const surfaceSubtle = Color(0xFFF4EFEA);
  static const border = Color(0xFFEBE6DC);
  static const borderFocus = Color(0xFFDCD5C9);
  static const ink = Color(0xFF191816);
  static const variant = Color(0xFF736E66);
  static const muted = Color(0xFF9E9990);
  static const success = Color(0xFF2D6A4F);
  static const successSoft = Color(0xFFEDF5F1);
  static const warning = Color(0xFFB7791F);
  static const danger = Color(0xFFB42318);
  static const gold = Color(0xFFB9822A);
  static const beige = surfaceSubtle;

  static const darkBackground = Color(0xFF141110);
  static const darkSurface = Color(0xFF1D1917);
  static const darkContainer = Color(0xFF27211D);
  static const darkBorder = Color(0xFF2F2924);
  static const darkText = Color(0xFFF3EEE8);
  static const darkMaple = Color(0xFFE5574B);
  static const darkGold = Color(0xFFE0A955);
}

const kDisplayFont = 'Space Grotesk';
const kTextFont = 'Hanken Grotesk';

/// Palette for Rin's custom components (header, dock, cards); light and dark.
@immutable
class RinPalette extends ThemeExtension<RinPalette> {
  const RinPalette({
    required this.background,
    required this.surface,
    required this.subtle,
    required this.border,
    required this.borderFocus,
    required this.primary,
    required this.primarySoft,
    required this.ink,
    required this.variant,
    required this.muted,
    required this.success,
    required this.successSoft,
  });

  static const light = RinPalette(
    background: Brand.background,
    surface: Brand.surface,
    subtle: Brand.surfaceSubtle,
    border: Brand.border,
    borderFocus: Brand.borderFocus,
    primary: Brand.maple,
    primarySoft: Brand.mapleSoft,
    ink: Brand.ink,
    variant: Brand.variant,
    muted: Brand.muted,
    success: Brand.success,
    successSoft: Brand.successSoft,
  );

  static const dark = RinPalette(
    background: Brand.darkBackground,
    surface: Brand.darkSurface,
    subtle: Brand.darkContainer,
    border: Brand.darkBorder,
    borderFocus: Color(0xFF3D3530),
    primary: Brand.darkMaple,
    primarySoft: Color(0xFF3A1C1A),
    ink: Brand.darkText,
    variant: Color(0xFFB3ACA2),
    muted: Color(0xFF8A847B),
    success: Color(0xFF6FBF96),
    successSoft: Color(0xFF1F2E26),
  );

  final Color background, surface, subtle, border, borderFocus, primary, primarySoft, ink, variant, muted, success,
      successSoft;

  @override
  RinPalette copyWith() => this;

  @override
  RinPalette lerp(ThemeExtension<RinPalette>? other, double t) => t < 0.5 || other is! RinPalette ? this : other;
}

extension RinTheme on BuildContext {
  RinPalette get rin => Theme.of(this).extension<RinPalette>() ?? RinPalette.light;
}

/// Display text (Space Grotesk).
TextStyle display(double size, {FontWeight weight = FontWeight.w600, Color? color, double? spacing, double? height}) =>
    TextStyle(fontFamily: kDisplayFont, fontSize: size, fontWeight: weight, color: color, letterSpacing: spacing, height: height);

/// Small uppercase section label (Space Grotesk, tracked).
TextStyle label(Color color, {double size = 11}) =>
    TextStyle(fontFamily: kDisplayFont, fontSize: size, fontWeight: FontWeight.w600, letterSpacing: 1.1, color: color);

ThemeData buildTheme(Brightness brightness) {
  final dark = brightness == Brightness.dark;
  final p = dark ? RinPalette.dark : RinPalette.light;
  final scheme = ColorScheme(
    brightness: brightness,
    primary: p.primary,
    onPrimary: Colors.white,
    primaryContainer: p.primarySoft,
    onPrimaryContainer: p.primary,
    secondary: dark ? Brand.darkGold : Brand.gold,
    onSecondary: Colors.white,
    error: dark ? const Color(0xFFFF8A80) : Brand.danger,
    onError: Colors.white,
    surface: p.surface,
    onSurface: p.ink,
    onSurfaceVariant: p.variant,
    surfaceContainerHighest: p.subtle,
    outline: p.border,
    outlineVariant: p.border,
  );
  final base = ThemeData(useMaterial3: true, colorScheme: scheme, fontFamily: kTextFont);
  return base.copyWith(
    extensions: [p],
    scaffoldBackgroundColor: p.background,
    textTheme: base.textTheme.apply(bodyColor: p.ink, displayColor: p.ink).copyWith(
          headlineMedium: display(26, color: p.ink, spacing: -0.4),
          titleLarge: display(20, color: p.ink, spacing: -0.2),
          titleMedium: display(16, weight: FontWeight.w500, color: p.ink),
          titleSmall: label(p.variant),
          labelLarge: display(14, weight: FontWeight.w500, color: p.ink),
        ),
    appBarTheme: AppBarTheme(
      backgroundColor: p.background,
      foregroundColor: p.ink,
      surfaceTintColor: Colors.transparent,
      elevation: 0,
      scrolledUnderElevation: 0,
      centerTitle: false,
      titleTextStyle: display(17, color: p.ink, spacing: -0.2),
    ),
    cardTheme: CardThemeData(
      color: p.surface,
      elevation: 0,
      margin: EdgeInsets.zero,
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(18), side: BorderSide(color: p.border)),
    ),
    dividerTheme: DividerThemeData(color: p.border, thickness: 1, space: 1),
    inputDecorationTheme: InputDecorationTheme(
      filled: true,
      fillColor: p.surface,
      hintStyle: TextStyle(color: p.muted),
      border: OutlineInputBorder(borderRadius: BorderRadius.circular(14), borderSide: BorderSide(color: p.border)),
      enabledBorder: OutlineInputBorder(borderRadius: BorderRadius.circular(14), borderSide: BorderSide(color: p.border)),
      focusedBorder:
          OutlineInputBorder(borderRadius: BorderRadius.circular(14), borderSide: BorderSide(color: p.borderFocus, width: 1.5)),
    ),
    filledButtonTheme: FilledButtonThemeData(
      style: FilledButton.styleFrom(
        backgroundColor: p.primary,
        foregroundColor: Colors.white,
        textStyle: display(14, weight: FontWeight.w500),
        shape: const StadiumBorder(),
      ),
    ),
    outlinedButtonTheme: OutlinedButtonThemeData(
      style: OutlinedButton.styleFrom(
        foregroundColor: p.ink,
        side: BorderSide(color: p.border),
        textStyle: display(14, weight: FontWeight.w500),
        shape: const StadiumBorder(),
      ),
    ),
    textButtonTheme: TextButtonThemeData(
      style: TextButton.styleFrom(foregroundColor: p.variant, textStyle: display(13, weight: FontWeight.w500)),
    ),
    switchTheme: SwitchThemeData(
      trackColor: WidgetStateProperty.resolveWith((s) => s.contains(WidgetState.selected) ? p.primary : p.border),
      thumbColor: const WidgetStatePropertyAll(Colors.white),
      trackOutlineColor: const WidgetStatePropertyAll(Colors.transparent),
    ),
    bottomSheetTheme: BottomSheetThemeData(backgroundColor: p.background, surfaceTintColor: Colors.transparent),
    dialogTheme: DialogThemeData(backgroundColor: p.surface, surfaceTintColor: Colors.transparent),
    snackBarTheme: SnackBarThemeData(backgroundColor: p.ink, contentTextStyle: TextStyle(color: p.background)),
    progressIndicatorTheme: ProgressIndicatorThemeData(color: p.primary),
  );
}

Color confidenceColor(String tag) => switch (tag) {
      'F' => Brand.success,
      'E' => Brand.warning,
      _ => Brand.danger,
    };

String confidenceLabel(String tag) => switch (tag) {
      'F' => 'Web verified',
      'E' => 'Web estimate',
      _ => 'Web uncertain',
    };

Color hexColor(String? hex, {Color fallback = Brand.gold}) {
  if (hex == null || !hex.startsWith('#') || hex.length != 7) return fallback;
  return Color(int.parse('FF${hex.substring(1)}', radix: 16));
}

/// The app icon (the maple leaf on beige) as a rounded tile.
class RinMark extends StatelessWidget {
  const RinMark({super.key, this.size = 56});

  final double size;

  @override
  Widget build(BuildContext context) => ClipRRect(
        borderRadius: BorderRadius.circular(size * 0.24),
        child: Image.asset('assets/brand/rin_icon.png', width: size, height: size, filterQuality: FilterQuality.medium),
      );
}

/// The maple leaf emblem in a white circle, as in the header and the chat hero.
class RinEmblem extends StatelessWidget {
  const RinEmblem({super.key, this.size = 32});

  final double size;

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    return Container(
      width: size,
      height: size,
      padding: EdgeInsets.all(size * 0.2),
      decoration: BoxDecoration(
        color: p.surface,
        shape: BoxShape.circle,
        border: Border.all(color: p.border),
        boxShadow: [BoxShadow(color: Colors.black.withValues(alpha: 0.03), blurRadius: size / 8, offset: const Offset(0, 1))],
      ),
      child: Image.asset('assets/brand/rin_leaf.png', filterQuality: FilterQuality.medium),
    );
  }
}
