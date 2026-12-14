import arrow
import requests

from winds_mobi_provider import Pressure, Provider, ProviderException, StationNames, StationStatus


class Pioupiou(Provider):
    provider_code = "pioupiou"
    provider_name = "openwindmap.org"
    provider_url = "https://www.openwindmap.org"

    def get_status(self, status, location_date, location_status, station_id):
        if status == "on":
            if location_date:
                if (arrow.utcnow().int_timestamp - location_date.int_timestamp) < 3600 * 24 * 15:
                    up_to_date = True
                else:
                    self.log.warning(f"'{station_id}': last known location date is {location_date.humanize()}")
                    up_to_date = False
            else:
                self.log.warning(f"'{station_id}': no last known location")
                return StationStatus.RED

            if location_status and up_to_date:
                return StationStatus.GREEN
            else:
                return StationStatus.ORANGE
        else:
            return StationStatus.HIDDEN

    def process_data(self):
        try:
            self.log.info("Processing Pioupiou data...")
            result = requests.get(
                "https://api.pioupiou.fr/v1/live-with-meta/all", timeout=(self.connect_timeout, self.read_timeout)
            )
            for piou_station in result.json()["data"]:
                piou_id = None
                station_id = None
                try:
                    piou_id = piou_station["id"]
                    short_name = piou_station.get("meta", {}).get("name", None)
                    location = piou_station["location"]
                    latitude = location.get("latitude")
                    longitude = location.get("longitude")
                    if (latitude is None or longitude is None) or (latitude == 0 and longitude == 0):
                        continue

                    location_date = None
                    if location.get("date"):
                        location_date = arrow.get(location["date"])

                    station = self.save_station(
                        piou_id,
                        lambda names: StationNames(short_name, names.name or short_name),
                        latitude,
                        longitude,
                        self.get_status(
                            piou_station["status"]["state"],
                            location_date,
                            location["success"],
                            self.get_station_id(piou_id),
                        ),
                        url=f"{self.provider_url}/PP{piou_id}",
                    )
                    station_id = station["_id"]

                    piou_measure = piou_station["measurements"]
                    last_measure_date = arrow.get(piou_measure["date"])
                    key = last_measure_date.int_timestamp
                    if not self.has_measure(station, key):
                        measure = self.create_measure(
                            station,
                            key,
                            piou_measure["wind_heading"],
                            piou_measure["wind_speed_avg"],
                            piou_measure["wind_speed_max"],
                            pressure=Pressure(qfe=piou_measure["pressure"], qnh=None, qff=None),
                        )
                        self.insert_measures(station, measure)

                except ProviderException as e:
                    self.log.warning(
                        f"Error while processing station '{station_id or self.get_station_id(piou_id)}': {e}"
                    )
                except Exception as e:
                    self.log.exception(
                        f"Error while processing station '{station_id or self.get_station_id(piou_id)}': {e}"
                    )

        except Exception as e:
            self.log.exception(f"Error while processing Pioupiou: {e}")

        self.log.info("Done !")


def pioupiou():
    Pioupiou().process_data()


if __name__ == "__main__":
    pioupiou()
