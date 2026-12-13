import requests

from winds_mobi_provider import Provider, ProviderException, StationNames, StationStatus


class Windspots(Provider):
    provider_code = "windspots"
    provider_name = "windspots.org"
    provider_url = "https://www.windspots.org"

    def process_data(self):
        try:
            self.log.info("Processing WindsSpots data...")
            result = requests.get(
                "https://api.windspots.org/mobile/stationinfo",
                timeout=(self.connect_timeout, self.read_timeout),
            )

            for windspots_station in result.json()["stationInfo"]:
                station_id = None
                try:
                    windspots_id = windspots_station["stationName"]
                    station = self.save_station(
                        windspots_id,
                        StationNames(windspots_station["shortName"], windspots_station["displayName"]),
                        windspots_station["latitude"],
                        windspots_station["longitude"],
                        StationStatus(windspots_station["status"]),
                        altitude=windspots_station["altitude"],
                    )
                    station_id = station["_id"]

                    try:
                        result = requests.get(
                            f"https://api.windspots.org/mobile/stationdata?station={windspots_id}",
                            timeout=(self.connect_timeout, self.read_timeout),
                        )
                        try:
                            windspots_measure = result.json()["stationData"]
                        except ValueError as e:
                            raise ProviderException("Action=Data return invalid json response") from e

                        key = int(windspots_measure["update"]) // 1000
                        if not self.has_measure(station, key):
                            try:
                                measure = self.create_measure(
                                    station,
                                    key,
                                    windspots_measure["direction"],
                                    windspots_measure.get("speed"),
                                    windspots_measure.get("gust"),
                                    temperature=windspots_measure.get("temperature"),
                                    humidity=windspots_measure.get("humidity"),
                                )
                                self.insert_measures(station, measure)
                            except ProviderException as e:
                                self.log.warning(
                                    f"Error while processing measure '{key}' for station '{station_id}': {e}"
                                )
                            except Exception as e:
                                self.log.exception(
                                    f"Error while processing measure '{key}' for station '{station_id}': {e}"
                                )

                    except Exception as e:
                        self.log.exception(f"Error while processing measure for station '{station_id}': {e}")
                except Exception as e:
                    self.log.exception(f"Error while processing station '{station_id}': {e}")
        except Exception as e:
            self.log.exception(f"Error while processing Windspots: {e}")

        self.log.info("Done !")


def windspots():
    Windspots().process_data()


if __name__ == "__main__":
    windspots()
