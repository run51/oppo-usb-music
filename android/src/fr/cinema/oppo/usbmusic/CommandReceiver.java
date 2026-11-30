package fr.cinema.oppo.usbmusic;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** Buttons of the notification: sends the key to the OPPO USB Music service. */
public class CommandReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        if (intent == null || !MediaControls.ACTION_COMMAND.equals(intent.getAction())) return;
        String key = intent.getStringExtra(MediaControls.EXTRA_KEY);
        if (key == null) return;
        if ("stop".equals(key)) {
            MediaControls controls = MediaControls.peek();
            if (controls != null) controls.hide();
        }
        MediaControls.send(context, key);
    }
}
