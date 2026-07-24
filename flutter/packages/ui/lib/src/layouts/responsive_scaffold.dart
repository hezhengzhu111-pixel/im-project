import 'package:flutter/material.dart';

import '../theme/im_tokens.dart';
import 'breakpoint.dart';
import 'breakpoint_scope.dart';

class ResponsiveNavDestination {
  const ResponsiveNavDestination({
    required this.icon,
    this.selectedIcon,
    required this.label,
    this.semanticIdentifier,
    this.route,
  });

  final IconData icon;
  final IconData? selectedIcon;
  final String label;
  final String? semanticIdentifier;
  final String? route;
}

class ResponsiveScaffold extends StatelessWidget {
  const ResponsiveScaffold({
    required this.destinations,
    required this.child,
    required this.selectedIndex,
    required this.onDestinationSelected,
    this.header,
    this.floatingActionButton,
    super.key,
  });

  final List<ResponsiveNavDestination> destinations;
  final Widget child;
  final int selectedIndex;
  final ValueChanged<int> onDestinationSelected;
  final Widget? header;
  final Widget? floatingActionButton;

  @override
  Widget build(BuildContext context) {
    final bp = BreakpointScope.of(context);
    final isDesktop = bp == Breakpoint.expanded || bp == Breakpoint.large;

    return isDesktop ? _buildDesktop(context) : _buildMobile(context);
  }

  Widget _buildDesktop(BuildContext context) {
    return Scaffold(
      backgroundColor: ImTokens.wechatPageBg,
      body: Row(
        children: [
          _DesktopNavRail(
            destinations: destinations,
            selectedIndex: selectedIndex,
            onDestinationSelected: onDestinationSelected,
            floatingActionButton: floatingActionButton,
          ),
          Expanded(
            child: Column(
              children: [
                if (header != null) header!,
                Expanded(child: child),
              ],
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildMobile(BuildContext context) {
    final theme = Theme.of(context);
    return Scaffold(
      backgroundColor: theme.brightness == Brightness.light
          ? ImTokens.wechatPageBg
          : theme.colorScheme.surfaceContainerHighest,
      appBar: header != null
          ? PreferredSize(
              preferredSize: const Size.fromHeight(56),
              child: header!,
            )
          : null,
      body: SafeArea(
        bottom: false,
        child: child,
      ),
      bottomNavigationBar: DecoratedBox(
        decoration: BoxDecoration(
          color: theme.colorScheme.surface,
          border: Border(top: BorderSide(color: theme.dividerColor)),
        ),
        child: SafeArea(
          top: false,
          child: NavigationBar(
            selectedIndex: selectedIndex,
            onDestinationSelected: onDestinationSelected,
            destinations: destinations
                .map(
                  (d) => NavigationDestination(
                    icon: Semantics(
                      identifier: d.semanticIdentifier,
                      child: Icon(d.icon),
                    ),
                    selectedIcon: Semantics(
                      identifier: d.semanticIdentifier,
                      child: Icon(d.selectedIcon ?? d.icon),
                    ),
                    label: d.label,
                  ),
                )
                .toList(),
          ),
        ),
      ),
      floatingActionButton: floatingActionButton,
    );
  }
}

class _DesktopNavRail extends StatelessWidget {
  const _DesktopNavRail({
    required this.destinations,
    required this.selectedIndex,
    required this.onDestinationSelected,
    this.floatingActionButton,
  });

  final List<ResponsiveNavDestination> destinations;
  final int selectedIndex;
  final ValueChanged<int> onDestinationSelected;
  final Widget? floatingActionButton;

  @override
  Widget build(BuildContext context) {
    return Container(
      width: ImTokens.layoutNavSidebarWidth,
      color: ImTokens.wechatSidebar,
      child: SafeArea(
        child: Column(
          children: [
            const SizedBox(height: 20),
            Container(
              width: 40,
              height: 40,
              decoration: BoxDecoration(
                color: ImTokens.wechatAvatarBg,
                borderRadius: BorderRadius.circular(8),
              ),
              child: const Icon(
                Icons.person,
                color: Color(0xFF9A9A9A),
                size: 24,
              ),
            ),
            const SizedBox(height: 24),
            for (var i = 0; i < destinations.length; i++)
              _NavIcon(
                icon: i == selectedIndex
                    ? destinations[i].selectedIcon ?? destinations[i].icon
                    : destinations[i].icon,
                tooltip: destinations[i].label,
                semanticIdentifier: destinations[i].semanticIdentifier,
                selected: i == selectedIndex,
                onPressed: () => onDestinationSelected(i),
              ),
            const Spacer(),
            if (floatingActionButton != null) ...[
              floatingActionButton!,
              const SizedBox(height: 12),
            ],
            Container(
              width: 40,
              height: 40,
              decoration: BoxDecoration(
                color: ImTokens.wechatAvatarBg,
                borderRadius: BorderRadius.circular(8),
              ),
              child: const Icon(
                Icons.person,
                color: Color(0xFF9A9A9A),
                size: 24,
              ),
            ),
            const SizedBox(height: 16),
          ],
        ),
      ),
    );
  }
}

class _NavIcon extends StatelessWidget {
  const _NavIcon({
    required this.icon,
    required this.tooltip,
    required this.onPressed,
    this.semanticIdentifier,
    this.selected = false,
  });

  final IconData icon;
  final String tooltip;
  final VoidCallback? onPressed;
  final String? semanticIdentifier;
  final bool selected;

  @override
  Widget build(BuildContext context) {
    final color = selected ? ImTokens.wechatGreen : const Color(0xFF9A9A9A);
    return Semantics(
      identifier: semanticIdentifier,
      button: true,
      child: Tooltip(
        message: tooltip,
        preferBelow: true,
        child: Material(
        color: Colors.transparent,
        child: InkWell(
          onTap: onPressed,
          hoverColor: ImTokens.wechatSidebarHover,
          child: AnimatedContainer(
            duration: ImTokens.animFast,
            width: ImTokens.layoutNavSidebarWidth,
            constraints: const BoxConstraints(minHeight: 56),
            padding: const EdgeInsets.symmetric(vertical: 8),
            decoration: BoxDecoration(
              border: selected
                  ? const Border(
                      bottom: BorderSide(
                        color: ImTokens.wechatGreen,
                        width: 3,
                      ),
                    )
                  : null,
            ),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                Icon(icon, size: 24, color: color),
              ],
            ),
          ),
        ),
        ),
      ),
    );
  }
}
