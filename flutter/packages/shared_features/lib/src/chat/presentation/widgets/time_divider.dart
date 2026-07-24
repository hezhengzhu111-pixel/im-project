import 'package:flutter/material.dart';
import 'package:im_ui/im_ui.dart';

class TimeDivider extends StatelessWidget {
  const TimeDivider({
    required this.time,
    super.key,
  });

  final String time;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 12),
      child: Center(
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 4),
          decoration: BoxDecoration(
            color: ImTokens.wechatTextTertiary.withValues(alpha: 0.15),
            borderRadius: BorderRadius.circular(4),
          ),
          child: Text(
            time,
            style: const TextStyle(
              fontSize: 12,
              color: ImTokens.wechatTimeLabel,
            ),
          ),
        ),
      ),
    );
  }

  static String formatTimeDivider(String time) {
    try {
      final dt = DateTime.parse(time);
      final now = DateTime.now();
      final hour = dt.hour.toString().padLeft(2, '0');
      final minute = dt.minute.toString().padLeft(2, '0');

      if (dt.year == now.year && dt.month == now.month && dt.day == now.day) {
        return '$hour:$minute';
      }

      final yesterday = now.subtract(const Duration(days: 1));
      if (dt.year == yesterday.year &&
          dt.month == yesterday.month &&
          dt.day == yesterday.day) {
        return '昨天 $hour:$minute';
      }

      final weekday = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];
      final diff = now.difference(dt).inDays;
      if (diff < 7) {
        return '${weekday[dt.weekday - 1]} $hour:$minute';
      }

      return '${dt.month}/${dt.day} $hour:$minute';
    } catch (_) {
      return time;
    }
  }

  static bool shouldShowDivider(String? previousTime, String currentTime) {
    if (previousTime == null) return true;
    try {
      final prev = DateTime.parse(previousTime);
      final curr = DateTime.parse(currentTime);
      return curr.difference(prev).inMinutes >= 5;
    } catch (_) {
      return true;
    }
  }
}
