import 'package:flutter/material.dart';
import '../theme/im_tokens.dart';

enum ContextMenuItemType { normal, danger, divider }

class ContextMenuItem {
  const ContextMenuItem({
    required this.label,
    this.icon,
    this.onTap,
    this.type = ContextMenuItemType.normal,
    this.enabled = true,
  });

  final String label;
  final IconData? icon;
  final VoidCallback? onTap;
  final ContextMenuItemType type;
  final bool enabled;

  static const ContextMenuItem divider = ContextMenuItem(
    label: '',
    type: ContextMenuItemType.divider,
  );
}

class WeChatContextMenu extends StatelessWidget {
  const WeChatContextMenu({
    required this.items,
    super.key,
  });

  final List<ContextMenuItem> items;

  static Future<void> show({
    required BuildContext context,
    required Offset position,
    required List<ContextMenuItem> items,
  }) async {
    final overlay = Overlay.of(context);
    late OverlayEntry entry;

    entry = OverlayEntry(
      builder: (context) => _ContextMenuOverlay(
        position: position,
        items: items,
        onDismiss: () => entry.remove(),
      ),
    );

    overlay.insert(entry);
  }

  @override
  Widget build(BuildContext context) {
    return Container(
      constraints: const BoxConstraints(minWidth: 120, maxWidth: 200),
      decoration: BoxDecoration(
        color: ImTokens.wechatContextBg,
        borderRadius: BorderRadius.circular(4),
        boxShadow: ImTokens.wechatContextShadow,
      ),
      child: ClipRRect(
        borderRadius: BorderRadius.circular(4),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: items.map((item) {
            if (item.type == ContextMenuItemType.divider) {
              return const Divider(
                height: 1,
                color: ImTokens.wechatContextDivider,
              );
            }
            return _ContextMenuItemWidget(item: item);
          }).toList(),
        ),
      ),
    );
  }
}

class _ContextMenuOverlay extends StatefulWidget {
  const _ContextMenuOverlay({
    required this.position,
    required this.items,
    required this.onDismiss,
  });

  final Offset position;
  final List<ContextMenuItem> items;
  final VoidCallback onDismiss;

  @override
  State<_ContextMenuOverlay> createState() => _ContextMenuOverlayState();
}

class _ContextMenuOverlayState extends State<_ContextMenuOverlay> {
  @override
  Widget build(BuildContext context) {
    return Stack(
      children: [
        Positioned.fill(
          child: GestureDetector(
            onTap: widget.onDismiss,
            behavior: HitTestBehavior.translucent,
            child: Container(
              color: Colors.transparent,
            ),
          ),
        ),
        Positioned(
          left: widget.position.dx,
          top: widget.position.dy,
          child: Material(
            color: Colors.transparent,
            child: WeChatContextMenu(items: widget.items),
          ),
        ),
      ],
    );
  }
}

class _ContextMenuItemWidget extends StatefulWidget {
  const _ContextMenuItemWidget({required this.item});

  final ContextMenuItem item;

  @override
  State<_ContextMenuItemWidget> createState() => _ContextMenuItemWidgetState();
}

class _ContextMenuItemWidgetState extends State<_ContextMenuItemWidget> {
  bool _isHovered = false;

  @override
  Widget build(BuildContext context) {
    final item = widget.item;
    final color = item.type == ContextMenuItemType.danger
        ? ImTokens.wechatUnread
        : item.enabled
            ? ImTokens.wechatTextPrimary
            : ImTokens.wechatTextTertiary;

    return MouseRegion(
      onEnter: (_) => setState(() => _isHovered = true),
      onExit: (_) => setState(() => _isHovered = false),
      cursor: item.enabled
          ? SystemMouseCursors.click
          : SystemMouseCursors.basic,
      child: GestureDetector(
        onTap: item.enabled ? item.onTap : null,
        child: Container(
          height: 32,
          padding: const EdgeInsets.symmetric(horizontal: 12),
          color: _isHovered && item.enabled
              ? ImTokens.wechatContextHover
              : Colors.transparent,
          child: Row(
            children: [
              if (item.icon != null) ...[
                Icon(
                  item.icon,
                  size: 16,
                  color: color,
                ),
                const SizedBox(width: 8),
              ],
              Expanded(
                child: Text(
                  item.label,
                  style: TextStyle(
                    fontSize: 14,
                    color: color,
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
