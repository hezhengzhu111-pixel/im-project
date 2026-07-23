import 'package:flutter/material.dart';
import 'package:im_core/core.dart';
import 'package:im_l10n/im_l10n.dart';
import 'package:im_ui/im_ui.dart';

class GroupTile extends StatelessWidget {
  const GroupTile({
    required this.group,
    this.session,
    this.isSelected = false,
    this.onTap,
    super.key,
  });
  final Group group;
  final ChatSession? session;
  final bool isSelected;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final loc = AppLocalizations.of(context)!;
    final lastMessageText = _lastMessageText(loc);
    final unreadCount = session?.unreadCount ?? 0;
    final memberCount = session?.memberCount ?? group.memberCount ?? 0;

    return Material(
      color: isSelected ? ImTokens.wechatSelectedBg : Colors.transparent,
      child: InkWell(
        onTap: onTap,
        hoverColor: ImTokens.wechatHoverBg,
        child: Container(
          height: 64,
          padding: const EdgeInsets.symmetric(horizontal: 12),
          decoration: const BoxDecoration(
            border: Border(
              bottom: BorderSide(
                color: ImTokens.wechatDivider,
                width: 0.5,
              ),
            ),
          ),
          child: Row(
            children: [
              ClipRRect(
                borderRadius: BorderRadius.circular(8),
                child: Container(
                  width: 40,
                  height: 40,
                  color: ImTokens.wechatAvatarBg,
                  child: group.avatar != null
                      ? Image.network(
                          group.avatar!,
                          fit: BoxFit.cover,
                        )
                      : Center(
                          child: Text(
                            group.name.isNotEmpty ? group.name[0] : '?',
                            style: const TextStyle(
                              fontSize: 16,
                              color: Color(0xFF4A4A4A),
                            ),
                          ),
                        ),
                ),
              ),
              const SizedBox(width: 12),
              Expanded(
                child: Column(
                  mainAxisAlignment: MainAxisAlignment.center,
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Row(
                      children: [
                        Expanded(
                          child: Text(
                            group.name,
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: const TextStyle(
                              fontSize: 14,
                              color: ImTokens.wechatTextPrimary,
                            ),
                          ),
                        ),
                        if (unreadCount > 0)
                          Container(
                            margin: const EdgeInsets.only(left: 6),
                            constraints: const BoxConstraints(
                              minWidth: 16,
                              minHeight: 16,
                            ),
                            padding: const EdgeInsets.symmetric(horizontal: 4),
                            alignment: Alignment.center,
                            decoration: BoxDecoration(
                              color: ImTokens.wechatUnread,
                              borderRadius: BorderRadius.circular(8),
                            ),
                            child: Text(
                              unreadCount > 99 ? '99+' : '$unreadCount',
                              style: const TextStyle(
                                color: Colors.white,
                                fontSize: 10,
                                fontWeight: FontWeight.w500,
                              ),
                            ),
                          ),
                      ],
                    ),
                    const SizedBox(height: 4),
                    Text(
                      lastMessageText ??
                          '$memberCount ${loc.chatMemberCount(memberCount)}',
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: const TextStyle(
                        fontSize: 12,
                        color: ImTokens.wechatTextSecondary,
                      ),
                    ),
                  ],
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }

  String? _lastMessageText(AppLocalizations loc) {
    final last = session?.lastMessage;
    if (last == null) return null;
    final content = last.content.trim();
    if (content.isEmpty) return loc.groupLastMessageEmpty;
    return content;
  }
}
