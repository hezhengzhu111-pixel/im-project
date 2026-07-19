import 'package:flutter/material.dart';
import 'package:im_core/core.dart';
import 'package:im_ui/im_ui.dart';
import 'package:im_l10n/im_l10n.dart';

class SessionTile extends StatefulWidget {
  const SessionTile({
    required this.session,
    required this.isSelected,
    required this.onTap,
    super.key,
  });

  final ChatSession session;
  final bool isSelected;
  final VoidCallback onTap;

  @override
  State<SessionTile> createState() => _SessionTileState();
}

class _SessionTileState extends State<SessionTile> {
  bool _isHovered = false;

  @override
  Widget build(BuildContext context) {
    final lastMsg = widget.session.lastMessage;
    final isPinned =
        widget.session.isPinned == true || widget.session.pinned == true;
    final isMuted =
        widget.session.isMuted == true || widget.session.muted == true;
    final background = widget.isSelected
        ? ImTokens.wechatSelectedBg
        : _isHovered
            ? ImTokens.wechatHoverBg
            : Colors.transparent;

    return MouseRegion(
      onEnter: (_) => setState(() => _isHovered = true),
      onExit: (_) => setState(() => _isHovered = false),
      child: Semantics(
        label: widget.session.targetName.isNotEmpty
            ? widget.session.targetName
            : AppLocalizations.of(context)!.chatSelectSession,
        button: true,
        selected: widget.isSelected,
        child: Material(
          color: background,
          child: InkWell(
            onTap: widget.onTap,
            child: Container(
              height: 64,
              padding: const EdgeInsets.symmetric(horizontal: 12),
              decoration: BoxDecoration(
                border: Border(
                  bottom: BorderSide(
                    color: ImTokens.wechatDivider,
                    width: 0.5,
                  ),
                ),
              ),
              child: Row(
                children: [
                  CircleAvatar(
                    radius: 22,
                    backgroundColor: ImTokens.wechatAvatarBg,
                    backgroundImage: widget.session.targetAvatar != null
                        ? NetworkImage(widget.session.targetAvatar!)
                        : null,
                    child: widget.session.targetAvatar == null
                        ? Text(
                            widget.session.targetName.isNotEmpty
                                ? widget.session.targetName[0].toUpperCase()
                                : '?',
                            style: const TextStyle(
                              color: Color(0xFF4A4A4A),
                              fontSize: 16,
                              fontWeight: FontWeight.w600,
                            ),
                          )
                        : null,
                  ),
                  const SizedBox(width: 10),
                  Expanded(
                    child: Column(
                      mainAxisAlignment: MainAxisAlignment.center,
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Row(
                          children: [
                            Expanded(
                              child: Text(
                                widget.session.targetName,
                                maxLines: 1,
                                overflow: TextOverflow.ellipsis,
                                style: const TextStyle(
                                  fontWeight: FontWeight.w400,
                                  color: ImTokens.wechatTextPrimary,
                                  fontSize: 14,
                                ),
                              ),
                            ),
                            if (isPinned) ...[
                              const SizedBox(width: 4),
                              Icon(
                                Icons.push_pin,
                                size: 12,
                                color: ImTokens.wechatTextTertiary,
                              ),
                            ],
                            if (isMuted) ...[
                              const SizedBox(width: 4),
                              Icon(
                                Icons.volume_off,
                                size: 13,
                                color: ImTokens.wechatTextTertiary,
                              ),
                            ],
                            if (widget.session.lastMessageTime != null) ...[
                              const SizedBox(width: 8),
                              Text(
                                _formatTime(widget.session.lastMessageTime!),
                                style: const TextStyle(
                                  color: ImTokens.wechatTextTertiary,
                                  fontSize: 11,
                                ),
                              ),
                            ],
                          ],
                        ),
                        const SizedBox(height: 4),
                        Row(
                          children: [
                            Expanded(
                              child: Text(
                                _lastMessagePreview(lastMsg),
                                maxLines: 1,
                                overflow: TextOverflow.ellipsis,
                                style: const TextStyle(
                                  color: ImTokens.wechatTextSecondary,
                                  fontSize: 12,
                                ),
                              ),
                            ),
                            if (widget.session.unreadCount > 0)
                              Container(
                                margin: const EdgeInsets.only(left: 6),
                                constraints: const BoxConstraints(
                                  minWidth: 16,
                                  minHeight: 16,
                                ),
                                padding:
                                    const EdgeInsets.symmetric(horizontal: 4),
                                alignment: Alignment.center,
                                decoration: BoxDecoration(
                                  color: ImTokens.wechatUnread,
                                  borderRadius: BorderRadius.circular(8),
                                ),
                                child: Text(
                                  widget.session.unreadCount > 99
                                      ? '99+'
                                      : '${widget.session.unreadCount}',
                                  style: const TextStyle(
                                    color: Colors.white,
                                    fontSize: 10,
                                    fontWeight: FontWeight.w500,
                                  ),
                                ),
                              ),
                          ],
                        ),
                      ],
                    ),
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }

  String _lastMessagePreview(Message? message) {
    if (message == null) return '';
    if (message.content.trim().isNotEmpty) return message.content;
    return switch (message.messageType.toUpperCase()) {
      'IMAGE' => '[图片]',
      'FILE' => '[文件]',
      'VOICE' => '[语音]',
      'VIDEO' => '[视频]',
      _ => '',
    };
  }

  String _formatTime(String time) {
    try {
      final dt = DateTime.parse(time);
      final now = DateTime.now();
      if (dt.year == now.year && dt.month == now.month && dt.day == now.day) {
        return '${dt.hour.toString().padLeft(2, '0')}:${dt.minute.toString().padLeft(2, '0')}';
      }
      return '${dt.month}/${dt.day}';
    } catch (_) {
      return time;
    }
  }
}
