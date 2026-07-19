import 'package:flutter/material.dart';
import 'package:im_ui/im_ui.dart';

class DropOverlay extends StatelessWidget {
  const DropOverlay({
    required this.isVisible,
    super.key,
  });

  final bool isVisible;

  @override
  Widget build(BuildContext context) {
    if (!isVisible) return const SizedBox.shrink();

    return Container(
      color: ImTokens.wechatPageBg.withValues(alpha: 0.9),
      child: Center(
        child: Container(
          width: 240,
          height: 240,
          decoration: BoxDecoration(
            color: ImTokens.wechatPanelBg,
            borderRadius: BorderRadius.circular(16),
            border: Border.all(
              color: ImTokens.wechatGreen,
              width: 2,
              strokeAlign: BorderSide.strokeAlignInside,
            ),
          ),
          child: Column(
            mainAxisAlignment: MainAxisAlignment.center,
            children: [
              Icon(
                Icons.cloud_upload_outlined,
                size: 64,
                color: ImTokens.wechatGreen,
              ),
              const SizedBox(height: 16),
              const Text(
                '拖拽到此处发送',
                style: TextStyle(
                  fontSize: 16,
                  color: ImTokens.wechatTextPrimary,
                  fontWeight: FontWeight.w500,
                ),
              ),
              const SizedBox(height: 8),
              const Text(
                '支持图片、文件',
                style: TextStyle(
                  fontSize: 14,
                  color: ImTokens.wechatTextSecondary,
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
