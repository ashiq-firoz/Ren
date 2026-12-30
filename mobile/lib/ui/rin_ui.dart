import 'package:flutter/material.dart';

import '../core/theme.dart';
import '../models/models.dart';

const _mono = TextStyle(fontFamily: 'monospace', fontFamilyFallback: ['Roboto Mono', 'Menlo', 'Courier']);

TextStyle mono(Color color, {double size = 11, FontWeight weight = FontWeight.w500}) =>
    _mono.copyWith(color: color, fontSize: size, fontWeight: weight, letterSpacing: 0.4);

/// Top bar: maple emblem, "Rin" + a small tag, optional subtitle; actions on the right. Hairline underneath.
class RinHeader extends StatelessWidget implements PreferredSizeWidget {
  const RinHeader({super.key, this.tag, this.subtitle, this.actions = const [], this.height = 64});

  final String? tag;
  final String? subtitle;
  final List<Widget> actions;
  final double height;

  @override
  Size get preferredSize => Size.fromHeight(height);

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    return Container(
      decoration: BoxDecoration(
        color: p.background.withValues(alpha: 0.96),
        border: Border(bottom: BorderSide(color: p.border.withValues(alpha: 0.8))),
      ),
      child: SafeArea(
        bottom: false,
        child: SizedBox(
          height: height,
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 20),
            child: Row(children: [
              const RinEmblem(size: 32),
              const SizedBox(width: 12),
              Expanded(
                child: Column(mainAxisAlignment: MainAxisAlignment.center, crossAxisAlignment: CrossAxisAlignment.start, children: [
                  Row(crossAxisAlignment: CrossAxisAlignment.center, children: [
                    Text('Rin', style: display(17, color: p.ink, spacing: -0.3)),
                    if (tag != null) ...[
                      const SizedBox(width: 6),
                      Text(tag!.toUpperCase(), style: label(p.muted, size: 10)),
                    ],
                  ]),
                  if (subtitle != null)
                    Text(subtitle!, maxLines: 1, overflow: TextOverflow.ellipsis, style: TextStyle(fontSize: 11, color: p.variant)),
                ]),
              ),
              for (final a in actions) Padding(padding: const EdgeInsets.only(left: 8), child: a),
            ]),
          ),
        ),
      ),
    );
  }
}

/// Small rounded status pill with a dot.
class RinPill extends StatelessWidget {
  const RinPill(this.text, {super.key, this.dot, this.background, this.foreground});

  final String text;
  final Color? dot;
  final Color? background;
  final Color? foreground;

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
      decoration: BoxDecoration(
        color: background ?? p.surface,
        borderRadius: BorderRadius.circular(99),
        border: background == null ? Border.all(color: p.border) : null,
      ),
      child: Row(mainAxisSize: MainAxisSize.min, children: [
        if (dot != null) ...[
          Container(width: 6, height: 6, decoration: BoxDecoration(color: dot, shape: BoxShape.circle)),
          const SizedBox(width: 6),
        ],
        Text(text, style: display(11, weight: FontWeight.w500, color: foreground ?? p.variant, spacing: 0.4)),
      ]),
    );
  }
}

/// Initials avatar with a hairline ring (the app keeps no photo).
class RinAvatar extends StatelessWidget {
  const RinAvatar(this.name, {super.key, this.size = 32, this.onTap});

  final String name;
  final double size;
  final VoidCallback? onTap;

  String get initials {
    final parts = name.trim().split(RegExp(r'\s+')).where((s) => s.isNotEmpty).toList();
    if (parts.isEmpty) return '·';
    return (parts.first[0] + (parts.length > 1 ? parts.last[0] : '')).toUpperCase();
  }

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    return GestureDetector(
      onTap: onTap,
      child: Container(
        width: size,
        height: size,
        alignment: Alignment.center,
        decoration: BoxDecoration(color: p.primarySoft, shape: BoxShape.circle, border: Border.all(color: p.border)),
        child: Text(initials, style: display(size * 0.38, color: p.primary)),
      ),
    );
  }
}

/// 32 px round icon button on the surface, as used for header actions.
class RinIconButton extends StatelessWidget {
  const RinIconButton(this.icon, {super.key, required this.onTap, this.tooltip, this.color, this.size = 32});

  final IconData icon;
  final VoidCallback? onTap;
  final String? tooltip;
  final Color? color;
  final double size;

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    final button = Material(
      color: p.surface,
      shape: CircleBorder(side: BorderSide(color: p.border)),
      child: InkWell(
        customBorder: const CircleBorder(),
        onTap: onTap,
        child: SizedBox(width: size, height: size, child: Icon(icon, size: size * 0.55, color: color ?? p.variant)),
      ),
    );
    return tooltip == null ? button : Tooltip(message: tooltip!, child: button);
  }
}

/// White card with a hairline border and a whisper of shadow.
class RinCard extends StatelessWidget {
  const RinCard({super.key, required this.child, this.padding = const EdgeInsets.all(14), this.onTap, this.radius = 18, this.dashed = false});

  final Widget child;
  final EdgeInsets padding;
  final VoidCallback? onTap;
  final double radius;
  final bool dashed;

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    return Material(
      color: dashed ? Colors.transparent : p.surface,
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(radius), side: BorderSide(color: p.border)),
      shadowColor: Colors.black.withValues(alpha: 0.04),
      elevation: dashed ? 0 : 0.6,
      clipBehavior: Clip.antiAlias,
      child: InkWell(onTap: onTap, child: Padding(padding: padding, child: child)),
    );
  }
}

/// Uppercase section label with an optional right-hand note.
class SectionLabel extends StatelessWidget {
  const SectionLabel(this.text, {super.key, this.trailing, this.action});

  final String text;
  final String? trailing;
  final Widget? action;

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    return Padding(
      padding: const EdgeInsets.fromLTRB(4, 0, 4, 8),
      child: Row(children: [
        Expanded(child: Text(text.toUpperCase(), style: label(p.variant))),
        if (trailing != null) Text(trailing!, style: mono(p.variant)),
        ?action,
      ]),
    );
  }
}

/// A white group of rows separated by hairlines (settings style).
class GroupCard extends StatelessWidget {
  const GroupCard({super.key, required this.children});

  final List<Widget> children;

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    return RinCard(
      padding: EdgeInsets.zero,
      child: Column(children: [
        for (var i = 0; i < children.length; i++) ...[
          if (i > 0) Divider(height: 1, color: p.border.withValues(alpha: 0.8)),
          children[i],
        ],
      ]),
    );
  }
}

/// One settings row: title, subtitle, trailing control or chevron.
class SettingRow extends StatelessWidget {
  const SettingRow({super.key, required this.title, this.subtitle, this.trailing, this.onTap, this.badge, this.subtitleMono = false, this.leading});

  final String title;
  final String? subtitle;
  final Widget? trailing;
  final VoidCallback? onTap;
  final Widget? badge;
  final bool subtitleMono;
  final Widget? leading;

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    return InkWell(
      onTap: onTap,
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Row(children: [
          if (leading != null) ...[leading!, const SizedBox(width: 14)],
          Expanded(
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Row(children: [
                Flexible(child: Text(title, style: TextStyle(fontSize: 14, fontWeight: FontWeight.w500, color: p.ink))),
                if (badge != null) ...[const SizedBox(width: 8), badge!],
              ]),
              if (subtitle != null)
                Padding(
                  padding: const EdgeInsets.only(top: 2),
                  child: Text(subtitle!,
                      maxLines: 2,
                      overflow: TextOverflow.ellipsis,
                      style: subtitleMono ? mono(p.variant, size: 12) : TextStyle(fontSize: 12, color: p.variant)),
                ),
            ]),
          ),
          const SizedBox(width: 12),
          trailing ?? (onTap != null ? Icon(Icons.chevron_right, size: 20, color: p.variant) : const SizedBox()),
        ]),
      ),
    );
  }
}

/// Small rectangular badge ("Active", "Owner").
class RinBadge extends StatelessWidget {
  const RinBadge(this.text, {super.key, this.accent = false});

  final String text;
  final bool accent;

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
      decoration: BoxDecoration(color: accent ? p.primarySoft : p.subtle, borderRadius: BorderRadius.circular(5)),
      child: Text(text, style: mono(accent ? p.primary : p.variant, size: 10)),
    );
  }
}

/// The design's switch: maple track when on, hairline track when off, white knob.
class RinSwitch extends StatelessWidget {
  const RinSwitch({super.key, required this.value, required this.onChanged});

  final bool value;
  final ValueChanged<bool>? onChanged;

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    final enabled = onChanged != null;
    return Semantics(
      toggled: value,
      enabled: enabled,
      child: GestureDetector(
        onTap: enabled ? () => onChanged!(!value) : null,
        child: Opacity(
          opacity: enabled ? 1 : 0.45,
          child: AnimatedContainer(
            duration: const Duration(milliseconds: 180),
            width: 44,
            height: 24,
            padding: const EdgeInsets.all(2),
            alignment: value ? Alignment.centerRight : Alignment.centerLeft,
            decoration: BoxDecoration(color: value ? p.primary : p.border, borderRadius: BorderRadius.circular(99)),
            child: Container(
              width: 20,
              height: 20,
              decoration: BoxDecoration(
                color: Colors.white,
                shape: BoxShape.circle,
                boxShadow: [BoxShadow(color: Colors.black.withValues(alpha: 0.12), blurRadius: 2, offset: const Offset(0, 1))],
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// − value + stepper in a pill.
class RinStepper extends StatelessWidget {
  const RinStepper({super.key, required this.value, required this.onChanged, this.min = 5, this.max = 60, this.step = 5, this.suffix = ''});

  final int value;
  final ValueChanged<int> onChanged;
  final int min, max, step;
  final String suffix;

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    Widget btn(IconData icon, int next, String tip) => Tooltip(
          message: tip,
          child: InkWell(
            customBorder: const CircleBorder(),
            onTap: next >= min && next <= max ? () => onChanged(next) : null,
            child: Container(
              width: 24,
              height: 24,
              decoration: BoxDecoration(color: p.surface, shape: BoxShape.circle, border: Border.all(color: p.border)),
              child: Icon(icon, size: 13, color: p.ink),
            ),
          ),
        );
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 4),
      decoration: BoxDecoration(color: p.background, borderRadius: BorderRadius.circular(99), border: Border.all(color: p.border)),
      child: Row(mainAxisSize: MainAxisSize.min, children: [
        btn(Icons.remove, value - step, 'Fewer'),
        Padding(
          padding: const EdgeInsets.symmetric(horizontal: 8),
          child: Text.rich(TextSpan(children: [
            TextSpan(text: '$value', style: mono(p.ink, size: 13, weight: FontWeight.w600)),
            TextSpan(text: suffix, style: mono(p.variant, size: 10)),
          ])),
        ),
        btn(Icons.add, value + step, 'More'),
      ]),
    );
  }
}

/// Category filter chip: charcoal when selected, white with a hairline otherwise.
class RinFilterChip extends StatelessWidget {
  const RinFilterChip(this.text, {super.key, required this.selected, required this.onTap, this.count});

  final String text;
  final bool selected;
  final VoidCallback onTap;
  final int? count;

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    return Material(
      color: selected ? p.ink : p.surface,
      shape: StadiumBorder(side: BorderSide(color: selected ? p.ink : p.border)),
      child: InkWell(
        customBorder: const StadiumBorder(),
        onTap: onTap,
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 6),
          child: Row(mainAxisSize: MainAxisSize.min, children: [
            Text(text, style: TextStyle(fontSize: 12, fontWeight: FontWeight.w500, color: selected ? p.background : p.variant)),
            if (count != null) ...[
              const SizedBox(width: 6),
              Text('$count', style: mono(selected ? p.background.withValues(alpha: 0.75) : p.muted, size: 10)),
            ],
          ]),
        ),
      ),
    );
  }
}

/// The app's letter tile, tinted with its brand colour (dark brands get a solid tile).
class AppTile extends StatelessWidget {
  const AppTile(this.app, {super.key, this.size = 40});

  final CatalogApp app;
  final double size;

  @override
  Widget build(BuildContext context) {
    final brand = hexColor(app.brandColor);
    final darkBrand = brand.computeLuminance() < 0.05;
    final light = brand.computeLuminance() > 0.55;
    final fg = darkBrand ? Colors.white : (light ? Color.lerp(brand, Colors.black, 0.45)! : brand);
    final icon = switch (app.kind) {
      'ride_hailing' => Icons.directions_car_outlined,
      'travel' => Icons.flight_takeoff,
      _ => null,
    };
    return Container(
      width: size,
      height: size,
      alignment: Alignment.center,
      decoration: BoxDecoration(
        color: darkBrand ? brand : Color.alphaBlend(brand.withValues(alpha: 0.08), Colors.white),
        borderRadius: BorderRadius.circular(size * 0.3),
        border: darkBrand ? null : Border.all(color: brand.withValues(alpha: 0.22)),
      ),
      child: icon != null && darkBrand
          ? Icon(icon, size: size * 0.5, color: fg)
          : Text(app.name.characters.first, style: display(size * 0.4, color: fg)),
    );
  }
}

/// Floating dock navigation (Chat · Apps · Memory · Settings).
class RinDock extends StatelessWidget {
  const RinDock({super.key, required this.index, required this.onTap, required this.items, this.badges = const {}});

  final int index;
  final ValueChanged<int> onTap;
  final List<(IconData, IconData, String)> items;
  final Map<int, int> badges;

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    return SafeArea(
      top: false,
      child: Padding(
        padding: const EdgeInsets.fromLTRB(20, 0, 20, 12),
        child: Center(
          heightFactor: 1,
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 420),
            child: Container(
              height: 60,
              padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 6),
              decoration: BoxDecoration(
                color: p.surface.withValues(alpha: 0.97),
                borderRadius: BorderRadius.circular(99),
                border: Border.all(color: p.border),
                boxShadow: [BoxShadow(color: Colors.black.withValues(alpha: 0.06), blurRadius: 24, offset: const Offset(0, 8))],
              ),
              child: Row(mainAxisAlignment: MainAxisAlignment.spaceAround, children: [
                for (var i = 0; i < items.length; i++)
                  Semantics(
                    selected: i == index,
                    button: true,
                    label: items[i].$3,
                    child: GestureDetector(
                      behavior: HitTestBehavior.opaque,
                      onTap: () => onTap(i),
                      child: AnimatedContainer(
                        duration: const Duration(milliseconds: 160),
                        constraints: const BoxConstraints(minWidth: 60),
                        height: 46,
                        padding: const EdgeInsets.symmetric(horizontal: 10),
                        decoration: BoxDecoration(
                          color: i == index ? p.primarySoft : Colors.transparent,
                          borderRadius: BorderRadius.circular(99),
                        ),
                        child: Column(mainAxisAlignment: MainAxisAlignment.center, children: [
                          Badge(
                            isLabelVisible: (badges[i] ?? 0) > 0,
                            label: Text('${badges[i] ?? 0}'),
                            backgroundColor: p.primary,
                            child: Icon(i == index ? items[i].$2 : items[i].$1, size: 20, color: i == index ? p.primary : p.variant),
                          ),
                          const SizedBox(height: 2),
                          Text(items[i].$3,
                              style: display(10, weight: i == index ? FontWeight.w600 : FontWeight.w500, color: i == index ? p.primary : p.variant)),
                        ]),
                      ),
                    ),
                  ),
              ]),
            ),
          ),
        ),
      ),
    );
  }
}

/// A rounded box with a dashed hairline border (quiet footnotes).
class DashedBox extends StatelessWidget {
  const DashedBox({super.key, required this.child, this.radius = 14, this.padding = const EdgeInsets.all(12)});

  final Widget child;
  final double radius;
  final EdgeInsets padding;

  @override
  Widget build(BuildContext context) => CustomPaint(
        painter: _DashPainter(context.rin.borderFocus, radius),
        child: Padding(padding: padding, child: child),
      );
}

class _DashPainter extends CustomPainter {
  _DashPainter(this.color, this.radius);

  final Color color;
  final double radius;

  @override
  void paint(Canvas canvas, Size size) {
    final paint = Paint()
      ..color = color
      ..style = PaintingStyle.stroke
      ..strokeWidth = 1;
    final path = Path()..addRRect(RRect.fromRectAndRadius(Offset.zero & size, Radius.circular(radius)));
    for (final metric in path.computeMetrics()) {
      for (double d = 0; d < metric.length; d += 8) {
        canvas.drawPath(metric.extractPath(d, (d + 4).clamp(0, metric.length)), paint);
      }
    }
  }

  @override
  bool shouldRepaint(_DashPainter old) => old.color != color || old.radius != radius;
}

/// Bottom space taken by the floating dock (plus the system inset) — add it to scrolling tab content.
double dockInset(BuildContext context) => MediaQuery.paddingOf(context).bottom;
