package pl.arena.stopprobe;

import android.app.Activity;
import android.os.Bundle;
import android.widget.TextView;

/** Public key enrollment is a separate, local operator action. No API signs caller data. */
public final class ProvisionActivity extends Activity {
    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        TextView view = new TextView(this);
        view.setTextIsSelectable(true);
        view.setText("Supervisor public key unavailable");
        setContentView(view);
        new Thread(() -> {
            try {
                String publicKey = ObserverTransport.provisionPublicKey();
                runOnUiThread(() -> view.setText("Arena STOP supervisor\n" + SupervisorConfig.ORIGIN
                    + "\nWorker: " + SupervisorConfig.WORKER_ID + "\nPublic key (DER hex):\n" + publicKey));
            } catch (Exception unavailable) {
                runOnUiThread(() -> view.setText("Supervisor public key unavailable"));
            }
        }, "arena-supervisor-provision").start();
    }
}
