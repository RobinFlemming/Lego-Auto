from flask import Flask, render_template, request, Response, jsonify
import cv2
import time
import logging
import pigpio
import os
import threading
# Import für den Batterie-Sensor
from ina219 import INA219

# --- 1. SETUP (PIGPIO) ---
pi = pigpio.pi()
if not pi.connected:
    print("FEHLER: 'pigpiod' läuft nicht! (sudo pigpiod)")
    exit()

# PINS
SERVO_PIN = 18
PIN_MOTOR_IN1 = 24
PIN_MOTOR_IN2 = 23

# Watchdog Variable
last_command_time = time.time()

# Servo auf Mitte
pi.set_servo_pulsewidth(SERVO_PIN, 1500) 

# --- MOTOR SETUP ---
# Erhöht auf 1000 Hz für DRV8833 & Metallgetriebe (verhindert Fiepen)
MOTOR_FREQ = 1000 
pi.set_PWM_frequency(PIN_MOTOR_IN1, MOTOR_FREQ)
pi.set_PWM_frequency(PIN_MOTOR_IN2, MOTOR_FREQ)
pi.set_PWM_dutycycle(PIN_MOTOR_IN1, 0)
pi.set_PWM_dutycycle(PIN_MOTOR_IN2, 0)

# --- Batterie Sensor Setup ---
HAS_BATTERY_SENSOR = False
ina = None
try:
    ina = INA219(shunt_ohms=0.1, busnum=1)
    ina.configure()
    HAS_BATTERY_SENSOR = True
    print("✅ Batterie-Sensor (INA219) erfolgreich gestartet!")
except Exception as e:
    HAS_BATTERY_SENSOR = False
    print(f"⚠️ Warnung: Kein Batterie-Sensor gefunden: {e}")

# Settings
global_max_winkel = 60
global_sens = 2.0
rot_gain = 2.5
blau_gain = 2.0

# --- RUHE IM TERMINAL ---
log = logging.getLogger('werkzeug')
log.setLevel(logging.ERROR)

app = Flask(__name__)

# --- 2. KAMERA ---
print("Starte Kamera...")
try:
    from picamera2 import Picamera2
    picam2 = Picamera2()
    # Auflösung für bessere Performance
    config = picam2.create_preview_configuration(main={"size": (320, 180), "format": "RGB888"})
    picam2.configure(config)
    picam2.start()
    picam2.set_controls({"AwbEnable": False, "ColourGains": (rot_gain, blau_gain)})
except Exception as e:
    print(f"Kamera Warnung: {e}")

def generate_frames():
    while True:
        try:
            frame = picam2.capture_array()
            # Software-Flip falls nötig: frame = cv2.flip(frame, -1)
            ret, buffer = cv2.imencode('.jpg', frame, [int(cv2.IMWRITE_JPEG_QUALITY), 25])
            yield (b'--frame\r\n' b'Content-Type: image/jpeg\r\n\r\n' + buffer.tobytes() + b'\r\n')
        except:
            time.sleep(0.01)

# --- 3. WATCHDOG (Sicherheits-Stopp) ---
def watchdog_timer():
    global last_command_time
    while True:
        # Wenn länger als 0.5s kein Befehl kam: Stopp!
        if time.time() - last_command_time > 0.5:
            pi.set_PWM_dutycycle(PIN_MOTOR_IN1, 0)
            pi.set_PWM_dutycycle(PIN_MOTOR_IN2, 0)
        time.sleep(0.1)

threading.Thread(target=watchdog_timer, daemon=True).start()

# --- ROUTES ---

@app.route('/')
def index():
    return render_template('index.html', rot=rot_gain, blau=blau_gain)

@app.route('/video_feed')
def video_feed():
    return Response(generate_frames(), mimetype='multipart/x-mixed-replace; boundary=frame')

@app.route('/battery')
def battery():
    voltage = 0
    percentage = 0
    if HAS_BATTERY_SENSOR and ina is not None:
        try:
            voltage = ina.voltage()
            percentage = int(((voltage - 6.4) / 2.0) * 100)
            percentage = max(0, min(100, percentage))
        except: pass
    return jsonify(voltage=voltage, percentage=percentage)

@app.route('/lenkung', methods=['POST'])
def lenkung():
    global global_max_winkel, global_sens, last_command_time
    last_command_time = time.time() # Watchdog füttern
    try:
        data = request.get_json(silent=True)
        if not data: return "Err"
        w = data.get('winkel')
        if w is not None:
            raw = (90 - w) * global_sens
            if raw > global_max_winkel: raw = global_max_winkel
            if raw < -global_max_winkel: raw = -global_max_winkel
            pi.set_servo_pulsewidth(SERVO_PIN, 1500 + (raw * 11.11))
    except: pass
    return "OK"

@app.route('/antrieb', methods=['POST'])
def antrieb():
    global last_command_time
    last_command_time = time.time() # Watchdog füttern
    try:
        data = request.get_json(silent=True)
        if not data: return "Err"
        speed = int(data.get('speed', 0)) 
        
        # Power setzen
        duty = 255 if speed != 0 else 0
        
        if speed > 0:    # Vorwärts
            pi.set_PWM_dutycycle(PIN_MOTOR_IN1, duty)
            pi.set_PWM_dutycycle(PIN_MOTOR_IN2, 0)
        elif speed < 0:  # Rückwärts
            pi.set_PWM_dutycycle(PIN_MOTOR_IN1, 0)
            pi.set_PWM_dutycycle(PIN_MOTOR_IN2, duty)
        else:            # Stopp
            pi.set_PWM_dutycycle(PIN_MOTOR_IN1, 0)
            pi.set_PWM_dutycycle(PIN_MOTOR_IN2, 0)
    except: pass
    return jsonify({'status': 'ok'})

@app.route('/settings_lenkung', methods=['POST'])
def update_lenk():
    global global_max_winkel, global_sens
    data = request.get_json(silent=True)
    if data:
        if 'max' in data: global_max_winkel = int(data['max'])
        if 'sens' in data: global_sens = float(data['sens'])
    return "OK"

@app.route('/farbe_setzen', methods=['POST'])
def farbe():
    global rot_gain, blau_gain
    data = request.get_json(silent=True)
    if data:
        rot_gain = float(data['rot'])
        blau_gain = float(data['blau'])
        try: picam2.set_controls({"AwbEnable": False, "ColourGains": (rot_gain, blau_gain)})
        except: pass
    return "OK"

# NEU: Parken / Shutdown Route
@app.route('/shutdown', methods=['POST'])
def shutdown():
    print("Herunterfahren eingeleitet...")
    os.system("sudo shutdown -h now")
    return jsonify({"status": "ok"})

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=False, ssl_context='adhoc', threaded=True)
