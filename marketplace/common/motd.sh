#!/bin/sh
# Login banner: where the engine is and how to get started.
URL=$(cat /var/lib/adhara/url 2>/dev/null)
echo ""
if [ -n "$URL" ]; then
  echo " Adhara Engine is running at $URL"
else
  echo " Adhara Engine is starting (first boot takes 1-2 minutes)."
fi
echo " Run 'sudo adhara-info' for the setup code and useful commands."
echo ""
