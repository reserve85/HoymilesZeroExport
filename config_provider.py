import json
import logging
import time
from configparser import ConfigParser

logger = logging.getLogger()

MQTT_RECONNECT_MAX_DELAY_SECONDS = 30

def connect_mqtt_in_background(client, broker, port):
    """
    Connect without blocking: the script must also start and regulate while the broker is not reachable. The MQTT
    thread keeps trying to connect, also after a connection loss.
    """
    # checked here, because an error in the MQTT thread would only end that thread
    if not broker:
        raise ValueError("MQTT: no broker configured")
    if port <= 0:
        raise ValueError(f"MQTT: invalid port {port}")

    failure_logged = False

    def on_connect_fail(client, userdata):
        # log only the first failed attempt of an outage
        nonlocal failure_logged
        if not failure_logged:
            failure_logged = True
            logger.warning(f"MQTT broker {broker}:{port} is not reachable, retrying in the background")

    def on_disconnect(client, userdata, flags, reason_code, properties):
        nonlocal failure_logged
        failure_logged = False

    client.on_connect_fail = on_connect_fail
    client.on_disconnect = on_disconnect
    client.reconnect_delay_set(max_delay=MQTT_RECONNECT_MAX_DELAY_SECONDS)
    client.connect_async(broker, port)
    client.loop_start()

class ConfigProvider:

    def update(self):
        """
        This function is called every loop cycle. You can use it to update and cache your configuration from a remote
        source.
        """
        pass

    def get_powermeter_target_point(self):
        """
        The target power for powermeter in watts
        """
        pass

    def get_powermeter_max_point(self):
        """
        The maximum power of your powermeter for the normal "regulation loop".
        If your powermeter jumps over this point, the limit will be increased instantly. it is like a "super high priority limit change".
        If you defined ON_GRID_USAGE_JUMP_TO_LIMIT_PERCENT > 0, then the limit will jump to the defined percent when reaching this point.
        """
        pass
    
    def get_powermeter_min_point(self):
        """
        The minimum power of your powermeter for the normal "regulation loop".
        if your powermeter jumps under this point and ON_GRID_FEED_FAST_LIMIT_DECREASE = true, the limit will be reduced instantly. it is like a "super high priority limit change".
        """
        pass

    def on_grid_usage_jump_to_limit_percent(self):
        """
        If the powermeter jumps over the max point, the limit will be increased to this percent of the powermeter value.
        """
        pass
    
    def on_grid_feed_fast_limit_decrease(self):
        """
        If the powermeter falls below the min point, the limit will be immediatelly decreased.
        """
        pass    

    def get_powermeter_tolerance(self):
        """
        The tolerance for the powermeter in watts. If the powermeter value is in the range of target_point - tolerance and target_point + tolerance, the limit will not be changed.
        """
        pass

    def get_min_wattage_in_percent(self, inverter_idx):
        """
        The minimum limit in percent, e.g. 5% of your inverter power rating.
        """
        pass

    def get_normal_wattage(self, inverter_idx):
        """
        Maximum limit in watts when battery is high (above HOY_BATTERY_THRESHOLD_NORMAL_LIMIT_IN_V)
        """
        pass

    def get_reduce_wattage(self, inverter_idx):
        """
        Maximum limit in watts when battery is low (below HOY_BATTERY_THRESHOLD_REDUCE_LIMIT_IN_V)
        """
        pass

    def get_battery_priority(self, inverter_idx):
        """
        Define priority of the inverters (possible values: 1 (high) ... 5 (low); default = 1). Same priorities are also possible.

        example 1 (default):
        inverter 1 = 1000W, priority = 1 // inverter 2 = 500W, priority = 1:
        set limit of 1100W -> inverter 1 is set to 733W and inverter 2 is set to 367W
        set limit of 300W -> inverter 1 is set to 200W and inverter 2 is set to 100W

        example 2:
        inverter 1 = 1000W, priority = 1 // inverter 2 = 500W, priority = 2:
        set limit of 1100W -> inverter 1 is set to 1000W and inverter 2 is set to 100W
        set limit of 300W -> inverter 1 is set to 300W and inverter 2 is powered off
        """
        pass

    def get_inverter_enabled(self, inverter_idx):
        """
        Whether the inverter takes part in the regulation. If this changes to False while the script is running,
        the inverter is switched off; if it changes back to True, it is switched on again.
        """
        pass

    def get_battery_voltage(self, inverter_idx):
        """
        Battery voltage from an external source (e.g. a sensor directly at the battery) for battery mode.
        None means: use the panel voltage reported by the inverter.
        """
        pass


class ConfigFileConfigProvider(ConfigProvider):
    """
    This class reads the configuration from the fixed config file.
    """
    def __init__(self, config: ConfigParser):
        self.config = config

    def get_powermeter_target_point(self):
        return self.config.getint('CONTROL', 'POWERMETER_TARGET_POINT')

    def get_powermeter_max_point(self):
        return self.config.getint('CONTROL', 'POWERMETER_MAX_POINT')
    
    def get_powermeter_min_point(self):
        return self.config.getint('CONTROL', 'POWERMETER_MIN_POINT')

    def get_powermeter_tolerance(self):
        return self.config.getint('CONTROL', 'POWERMETER_TOLERANCE')

    def on_grid_usage_jump_to_limit_percent(self):
        return self.config.getint('COMMON', 'ON_GRID_USAGE_JUMP_TO_LIMIT_PERCENT')
    
    def on_grid_feed_fast_limit_decrease(self):
        return self.config.getboolean('COMMON', 'ON_GRID_FEED_FAST_LIMIT_DECREASE')    

    def get_min_wattage_in_percent(self, inverter_idx):
        return self.config.getint('INVERTER_' + str(inverter_idx + 1), 'HOY_MIN_WATT_IN_PERCENT')

    def get_normal_wattage(self, inverter_idx):
        return self.config.getint('INVERTER_' + str(inverter_idx + 1), 'HOY_BATTERY_NORMAL_WATT')

    def get_reduce_wattage(self, inverter_idx):
        return self.config.getint('INVERTER_' + str(inverter_idx + 1), 'HOY_BATTERY_REDUCE_WATT')

    def get_battery_priority(self, inverter_idx):
        return self.config.getint('INVERTER_' + str(inverter_idx + 1), 'HOY_BATTERY_PRIORITY')

    def get_inverter_enabled(self, inverter_idx):
        return self.config.getboolean('INVERTER_' + str(inverter_idx + 1), 'ENABLED', fallback=True)

    def get_battery_voltage(self, inverter_idx):
        return None


class ConfigProviderChain(ConfigProvider):
    """
    This class is a chain of config providers. It will call all the providers in the order they are given and return the
    first non-None value.

    This is useful if you want to combine multiple config sources, e.g. a config file and a MQTT topic.
    """
    def __init__(self, providers):
        self.providers = providers

    def update(self):
        for provider in self.providers:
            provider.update()

    def __getattribute__(self, name):
        if name in ['update', 'providers']:
            return object.__getattribute__(self, name)

        def method(*args, **kwargs):
            for provider in self.providers:
                f = getattr(provider, name)
                if callable(f):
                    value = f(*args, **kwargs)
                    if value is not None:
                        return value
            return None
        return method

class OverridingConfigProvider(ConfigProvider):
    """
    This class is a config provider that allows to override the config values from code.

    This can be used as a base class for config providers that allow to change the configuration
    using a push mechanism, e.g. MQTT or a REST API.
    """
    # an external battery voltage older than this is ignored (the source may be offline)
    battery_voltage_max_age_seconds = 300

    def __init__(self):
        self.common_config = {}
        self.inverter_config = []
        self.battery_voltage_time = {}

    @staticmethod
    def parse_bool(value):
        if isinstance(value, (bytes, bytearray)):
            value = value.decode()
        if isinstance(value, str):
            text = value.strip().lower()
            if text in ('true', '1', 'on', 'yes'):
                return True
            if text in ('false', '0', 'off', 'no'):
                return False
            raise ValueError(f"not a boolean: {value}")
        return bool(value)

    @staticmethod
    def cast_value(is_inverter_value, key, value):
        if is_inverter_value:
            if key in ['min_watt_in_percent', 'normal_watt', 'reduce_watt', 'battery_priority']:
                return int(value)
            elif key in ['enabled']:
                return OverridingConfigProvider.parse_bool(value)
            elif key in ['battery_voltage']:
                return float(value)
            else:
                raise ValueError(f"Unknown inverter key {key}")
        else:
            if key in ['powermeter_target_point', 'powermeter_max_point', 'powermeter_min_point', 'powermeter_tolerance', 'on_grid_usage_jump_to_limit_percent']:
                return int(value)
            elif key in ['on_grid_feed_fast_limit_decrease']:
                return OverridingConfigProvider.parse_bool(value)
            else:
                raise ValueError(f"Unknown common key {key}")

    def set_common_value(self, name, value):
        if value is None:
            if name in self.common_config:
                del self.common_config[name]
                logger.info(f"Unset common config value {name}")
        else:
            cast_value = self.cast_value(False, name, value)
            self.common_config[name] = cast_value
            logger.info(f"Set common config value {name} to {cast_value}")

    def set_inverter_value(self, inverter_idx: int, name: str, value):
        if value is None:
            if inverter_idx < len(self.inverter_config) and name in self.inverter_config[inverter_idx]:
                del self.inverter_config[inverter_idx][name]
                logger.info(f"Unset inverter {inverter_idx} config value {name}")
        else:
            while len(self.inverter_config) <= inverter_idx:
                self.inverter_config.append({})
            cast_value = self.cast_value(True, name, value)
            self.inverter_config[inverter_idx][name] = cast_value
            if name == 'battery_voltage':
                self.battery_voltage_time[inverter_idx] = time.time()
            logger.info(f"Set inverter {inverter_idx} config value {name} to {cast_value}")

    def get_powermeter_target_point(self):
        return self.common_config.get('powermeter_target_point')

    def get_powermeter_max_point(self):
        return self.common_config.get('powermeter_max_point')

    def get_powermeter_min_point(self):
        return self.common_config.get('powermeter_min_point')    

    def get_powermeter_tolerance(self):
        return self.common_config.get('powermeter_tolerance')

    def on_grid_usage_jump_to_limit_percent(self):
        return self.common_config.get('on_grid_usage_jump_to_limit_percent')
    
    def on_grid_feed_fast_limit_decrease(self):
        return self.common_config.get('on_grid_feed_fast_limit_decrease')    

    def get_min_wattage_in_percent(self, inverter_idx):
        if inverter_idx >= len(self.inverter_config):
            return None
        return self.inverter_config[inverter_idx].get('min_watt_in_percent')

    def get_normal_wattage(self, inverter_idx):
        if inverter_idx >= len(self.inverter_config):
            return None
        return self.inverter_config[inverter_idx].get('normal_watt')

    def get_reduce_wattage(self, inverter_idx):
        if inverter_idx >= len(self.inverter_config):
            return None
        return self.inverter_config[inverter_idx].get('reduce_watt')

    def get_battery_priority(self, inverter_idx):
        if inverter_idx >= len(self.inverter_config):
            return None
        return self.inverter_config[inverter_idx].get('battery_priority')

    def get_inverter_enabled(self, inverter_idx):
        if inverter_idx >= len(self.inverter_config):
            return None
        return self.inverter_config[inverter_idx].get('enabled')

    def get_battery_voltage(self, inverter_idx):
        if inverter_idx >= len(self.inverter_config):
            return None
        voltage = self.inverter_config[inverter_idx].get('battery_voltage')
        if voltage is None:
            return None
        age = time.time() - self.battery_voltage_time.get(inverter_idx, 0)
        if age > self.battery_voltage_max_age_seconds:
            logger.warning(f"External battery voltage of inverter {inverter_idx} is {int(age)} seconds old, using the panel voltage of the inverter instead")
            return None
        return voltage


class MqttHandler(OverridingConfigProvider):
    """
    Config provider that subscribes to a MQTT topic and updates the configuration from the messages.
    """
    def __init__(self, mqtt_broker, mqtt_port, client_id, mqtt_username, mqtt_password, topic_prefix, log_level,
                 discovery_prefix=None, inverter_count=0, sw_version=None):
        super().__init__()
        # Home Assistant MQTT discovery: None disables it
        self.discovery_prefix = discovery_prefix
        self.inverter_count = inverter_count
        self.sw_version = sw_version
        self.mqtt_broker = mqtt_broker
        self.mqtt_port = mqtt_port
        self.mqtt_username = mqtt_username
        self.mqtt_password = mqtt_password
        self.topic_prefix = topic_prefix
        self.set_topic = f"{self.topic_prefix}/set"
        self.reset_topic = f"{self.topic_prefix}/reset"
        self.log_level = log_level

        import paho.mqtt.client as mqtt
        self.mqtt_client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
        self.mqtt_client.will_set(f"{self.topic_prefix}/status", payload="offline", qos=1, retain=True)
        self.mqtt_client.on_connect = self.on_connect
        self.mqtt_client.on_message = self.on_message
        if self.mqtt_username is not None:
            self.mqtt_client.username_pw_set(self.mqtt_username, self.mqtt_password)
        connect_mqtt_in_background(self.mqtt_client, self.mqtt_broker, self.mqtt_port)

    def update(self):
        # Publish all config values to MQTT
        # iterate over copies: the MQTT thread can add or remove a key at any time (on_message)
        for key, value in list(self.common_config.items()):
            self.mqtt_client.publish(f"{self.topic_prefix}/state/{key}", payload=self.cast_value_for_publish(value), qos=1, retain=True)
        for inverter_idx, inverter_config in enumerate(list(self.inverter_config)):
            for key, value in list(inverter_config.items()):
                self.mqtt_client.publish(f"{self.topic_prefix}/state/inverter/{inverter_idx}/{key}", payload=self.cast_value_for_publish(value), qos=1, retain=True)

    def on_connect(self, client, userdata, flags, reason_code, properties):
        logger.info(f"MQTT: connected to {self.mqtt_broker} with result code {reason_code}")
        client.subscribe(f"{self.set_topic}/#")
        client.subscribe(f"{self.reset_topic}/#")
        client.publish(f"{self.topic_prefix}/status", payload="online", qos=1, retain=True)
        if self.discovery_prefix:
            self.publish_discovery()

    def discovery_messages(self):
        """
        Home Assistant MQTT discovery: one (topic, config) pair per entity. Home Assistant creates the entities
        from these messages, so nothing has to be configured by hand.
        """
        node_id = "hoymileszeroexport_" + "".join(c if c.isalnum() else "_" for c in self.topic_prefix)
        device = {
            "identifiers": [node_id],
            "name": "HoymilesZeroExport",
            "manufacturer": "reserve85",
            "model": "HoymilesZeroExport",
        }
        if self.sw_version:
            device["sw_version"] = str(self.sw_version)

        def entity(component, key, name, extra, settable=True):
            object_id = key.replace("/", "_")
            config = {
                "name": name,
                "unique_id": f"{node_id}_{object_id}",
                "state_topic": f"{self.topic_prefix}/state/{key}",
                "availability_topic": f"{self.topic_prefix}/status",
                "payload_available": "online",
                "payload_not_available": "offline",
                "device": device,
            }
            if settable:
                config["command_topic"] = f"{self.topic_prefix}/set/{key}"
            config.update(extra)
            return f"{self.discovery_prefix}/{component}/{node_id}/{object_id}/config", config

        def number(key, name, minimum, maximum, unit):
            return entity("number", key, name, {"min": minimum, "max": maximum, "step": 1, "mode": "box", "unit_of_measurement": unit})

        def switch(key, name):
            return entity("switch", key, name, {"payload_on": "true", "payload_off": "false", "state_on": "true", "state_off": "false"})

        def power_sensor(key, name):
            return entity("sensor", key, name, {"unit_of_measurement": "W", "device_class": "power", "state_class": "measurement"}, settable=False)

        messages = [
            number("powermeter_target_point", "Powermeter target point", -10000, 10000, "W"),
            number("powermeter_max_point", "Powermeter max point", -10000, 10000, "W"),
            number("powermeter_min_point", "Powermeter min point", -10000, 10000, "W"),
            number("powermeter_tolerance", "Powermeter tolerance", 0, 1000, "W"),
            number("on_grid_usage_jump_to_limit_percent", "On grid usage jump to limit", 0, 100, "%"),
            switch("on_grid_feed_fast_limit_decrease", "On grid feed fast limit decrease"),
            power_sensor("limit", "Limit"),
        ]
        for i in range(self.inverter_count):
            prefix = f"inverter/{i}"
            label = f"Inverter {i + 1}"
            messages += [
                switch(f"{prefix}/enabled", f"{label} enabled"),
                power_sensor(f"{prefix}/limit", f"{label} limit"),
                number(f"{prefix}/min_watt_in_percent", f"{label} min watt", 0, 100, "%"),
                number(f"{prefix}/normal_watt", f"{label} battery normal watt", 0, 10000, "W"),
                number(f"{prefix}/reduce_watt", f"{label} battery reduce watt", 0, 10000, "W"),
                number(f"{prefix}/battery_priority", f"{label} battery priority", 1, 5, None),
            ]
        return messages

    def publish_discovery(self):
        for topic, config in self.discovery_messages():
            config = {key: value for key, value in config.items() if value is not None}
            self.mqtt_client.publish(topic, payload=json.dumps(config), qos=1, retain=True)
        logger.info(f"Published Home Assistant MQTT discovery to {self.discovery_prefix}")

    def on_message(self, client, userdata, msg):
        try:
            self.handle_message(msg)
        except Exception as e:
            logger.error(f"Error handling message {msg.topic}: {e}")

    def handle_message(self, msg):
        if msg.topic.startswith(self.set_topic):
            topic_suffix = msg.topic[len(self.set_topic) + 1:]
            logger.info(f"Received set message for config value {topic_suffix} with payload {msg.payload}")

            def set_common_value(name):
                self.set_common_value(name, msg.payload)

            def set_inverter_value(inverter_idx, name):
                self.set_inverter_value(inverter_idx, name, msg.payload)

        elif msg.topic.startswith(self.reset_topic):
            topic_suffix = msg.topic[len(self.reset_topic) + 1:]
            logger.info(f"Received reset message for config value {topic_suffix}")

            def set_common_value(name):
                self.set_common_value(name, None)

            def set_inverter_value(inverter_idx, name):
                self.set_inverter_value(inverter_idx, name, None)
        else:
            logger.error(f"Invalid topic {msg.topic}")
            return

        if topic_suffix.startswith("inverter/"):
            inverter_topic_suffix = topic_suffix[len("inverter/"):]

            index_config_start_pos = inverter_topic_suffix.index("/")
            if index_config_start_pos == -1:
                logger.error(f"Invalid inverter config topic {msg.topic}")
                return

            inverter = int(inverter_topic_suffix[:index_config_start_pos])
            key = inverter_topic_suffix[index_config_start_pos + 1:]
            set_inverter_value(inverter, key)
        else:
            set_common_value(topic_suffix)

    def cast_value_for_publish(self, value):
        if type(value) == bool:
            return "true" if value else "false"
        return value

    def publish_state(self, key, value):
        self.mqtt_client.publish(f"{self.topic_prefix}/state/{key}", payload=self.cast_value_for_publish(value))

    def publish_inverter_state(self, inverter_idx, key, value):
        self.mqtt_client.publish(f"{self.topic_prefix}/state/inverter/{inverter_idx}/{key}", payload=self.cast_value_for_publish(value))

    def publish_log_record(self, record: logging.LogRecord):
        if self.log_level is None or record.levelno < self.log_level:
            return

        # Create a dictionary with the log record details
        log_message = {
            'name': record.name,
            'level': record.levelname,
            'msg': record.getMessage(),
            'exc_info': record.exc_info
        }

        # Convert the dictionary to a JSON-formatted string
        json_payload = json.dumps(log_message)

        # Publish the JSON-formatted log message to the MQTT topic
        self.mqtt_client.publish(f"{self.topic_prefix}/log", payload=json_payload)

    def stop(self):
        """
        Clean shutdown. The last will is only sent by the broker when the connection is lost, so the status has to be
        set to offline here; otherwise Home Assistant keeps showing the entities as available.
        """
        if getattr(self, 'stopped', False):
            return
        self.stopped = True
        try:
            logger.info("Disconnecting MQTT client")
            info = self.mqtt_client.publish(f"{self.topic_prefix}/status", payload="offline", qos=1, retain=True)
            if info is not None:
                info.wait_for_publish(timeout=2)
            self.mqtt_client.disconnect()
        except Exception as e:
            logger.error(f"Error on disconnecting MQTT client: {e}")

    def __del__(self):
        self.stop()
