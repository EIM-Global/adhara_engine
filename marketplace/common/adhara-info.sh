#!/usr/bin/env bash
# Show how to reach this Adhara Engine and how to sign in the first time.
URL=$(cat /var/lib/adhara/url 2>/dev/null || echo "(starting… check: systemctl status adhara-engine)")
echo "Adhara Engine: $URL"
if [ -r /root/adhara-setup-code ]; then
  echo "Setup code:    $(cat /root/adhara-setup-code)   (first sign-in only)"
else
  echo "Setup code:    sudo adhara-info"
fi
echo "Status:        sudo systemctl status adhara-engine"
echo "Logs:          cd /opt/adhara-engine && sudo docker compose logs -f api"
echo "Admin token:   cd /opt/adhara-engine && sudo make token   (if the first one was lost)"
echo "HTTPS:         sudo /opt/adhara-engine/scripts/adhara-secure.sh   (needs a domain)"
