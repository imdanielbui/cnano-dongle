if(CONFIG_SHIELD_CHARYBDIS_LEFT)
  target_sources(app PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/../src/charybdis_pmw3610_spi.c)
endif()

if(CONFIG_ZMK_USB AND CONFIG_USB_CDC_ACM AND CONFIG_SHIELD_CHARYBDIS_RIGHT)
  target_sources(app PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/../src/charybdis_navigation.c)
endif()
