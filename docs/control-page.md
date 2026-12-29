# 局域网统一控制台

手机或电脑连入小车所在的可信 Wi-Fi 后打开[统一控制台](https://192.168.1.204:8769/)。也可直接进入[遥控驾驶](https://192.168.1.204:8769/teleop)、[极速直驱](https://192.168.1.204:8769/direct)、[实验室建图](https://192.168.1.204:8769/lab)或[房间地图](https://192.168.1.204:8769/room)。原有的[控制电脑入口](http://127.0.0.1:8769/)仍可用。

普通 HTTP 首页自动跳转至 HTTPS。局域网入口由小车自身提供，控制台和直驱页可以直接读取车端服务。[纸团追踪](https://192.168.1.204:8769/paper/)和补图规划仍依赖 3090 电脑及其反向隧道。LingBot 三维重建只在控制电脑上使用。

## 首次连接

- 小车使用自签名服务器证书，未信任该证书的浏览器可能显示警告。通过已验证的车端管理连接取得 `~/.wheeltec-lan/lan.crt`，在小车上运行 `openssl x509 -in ~/.wheeltec-lan/lan.crt -noout -fingerprint -sha256 -ext subjectAltName`，核对证书指纹与地址。不要关闭浏览器的证书校验。
- 已登记的可信 Wi-Fi 内，打开页面即可获得当前设备的安全会话。同网段内能接入该网络的其他人也可能操作车辆。请保护好 Wi-Fi 访问权限，避免把控制端口转发到公网。
- 当前地址由路由器通过 DHCP 分配。需要长期保持地址时，在路由器上为小车无线网卡保留 `192.168.1.204`。若地址改变，可在支持本地名称解析的网络尝试 [wheeltec.local](https://wheeltec.local:8769/)，并按下文更新证书。
- 直驱接管会暂停跟随控制台。要切换模式，先点「停车并释放」。直驱不按雷达距离自动制动。

## 车端部署与回滚

本安装步骤适用于已经配置 `wheeltec-lan.service` 的小车，需要原有的 Tornado 网关 `~/.wheeltec-lan/gateway.py`、可信 WLAN 设置、证书及密钥，以及本机 18769 跟随服务和 12345 直驱服务。先更新跟随服务的共用导航模板。在确认没有驾驶或建图任务后，以车端用户从项目根目录运行以下命令。

```bash
bash ops/install-lan-console.sh 192.168.1.204
systemctl --user status wheeltec-lan.service
```

安装脚本核对无线网卡地址、可信网络与车端待机状态。它沿用原来的 HTTPS 访问限制，在地址不匹配或证书临近到期时使用车端现有密钥签发服务器证书。安装只替换局域网入口的启动配置，不改无线网卡设置或底盘服务。

安装输出的版本目录保存 `previous.crt` 和可能存在的 `previous.conf`。要回滚，待车辆空闲时将前者恢复为 `~/.wheeltec-lan/lan.crt`，将后者恢复为 `~/.config/systemd/user/wheeltec-lan.service.d/50-unified.conf`。若没有旧配置，则移除该覆盖文件。执行 `systemctl --user daemon-reload` 和 `systemctl --user restart wheeltec-lan`。回滚证书前应确认它覆盖当前地址。

[现场验证](../validation/2026-12-29-局域网统一控制台.md) · [本机连接与排障](deployment.md)
